from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from video_api.config import Settings
from video_api.pipeline.engine import ManimEngine, RemotionEngine, make_engine
from video_api.pipeline.llm import LLMClient
from video_api.pipeline.remotion_blueprint import (
    fake_remotion_blueprint,
    normalize_remotion_blueprint,
    sample_expr,
)
from video_api.pipeline.remotion_materialize import (
    RemotionMaterializer,
    fallback_custom_to_palette,
    validate_remotion_video_source,
)
from video_api.pipeline.remotion_scene_coder import (
    _batch_smoke_check,
    _select_scene_skills,
    _validate_static,
)
from video_api.schemas import RemotionBlueprint

REPO_ROOT = Path(__file__).resolve().parents[3]
REMOTION_DIR = REPO_ROOT / "apps" / "video-api" / "remotion"

# Symbols the scene-coder prompt (remotion_scene_coder._SYSTEM) advertises as
# importable "from ../../lib". The barrel MUST re-export every one of them, or a
# Custom scene that follows the prompt fails `tsc` and silently falls back to a
# BulletScene — which is exactly the bug this guards against.
_PROMISED_LIB_EXPORTS = [
    "AbsoluteFill", "tailFade", "cueOr", "colors", "alpha", "mx", "my",
    "AmbientBackground", "MathFormula", "CodeBlock", "Plot",
    "TitleBar", "Card", "Arrow", "Caption", "TextReveal", "BlurReveal",
    "MemoryGrid", "FlowToken", "BarChart", "Counter", "Zone", "Terminal",
    "KernelBadge", "HardwareBox", "Icon", "FitText", "fitText",
]


def _settings() -> Settings:
    return Settings(repo_root=REPO_ROOT, fake_llm=True)


# --------------------------------------------------------------------------- #
# Schema + fake blueprint
# --------------------------------------------------------------------------- #
def test_fake_remotion_blueprint_validates_and_passes_gates() -> None:
    bp = fake_remotion_blueprint("Explain the derivative", "math", 240)
    assert len(bp.scenes) >= 8
    assert bp.scenes[0].component == "TitleScene"
    assert bp.scenes[-1].component == "BulletScene"
    # keys ordered Scene1_..., Scene2_..., unique
    assert [s.key.split("_")[0] for s in bp.scenes] == [f"Scene{i}" for i in range(1, len(bp.scenes) + 1)]


def test_remotion_scene_text_alias() -> None:
    bp = fake_remotion_blueprint("x", "cs", 240)
    assert bp.scenes[0].text == bp.scenes[0].narration


def test_remotion_blueprint_rejects_short_narration() -> None:
    bp = fake_remotion_blueprint("x", "cs", 240).model_dump()
    for scene in bp["scenes"]:
        scene["narration"] = "Too short."
    with pytest.raises(Exception):
        RemotionBlueprint.model_validate(bp)


# --------------------------------------------------------------------------- #
# Normalisation
# --------------------------------------------------------------------------- #
def test_sample_expr_handles_bad_input() -> None:
    pts = sample_expr("sin(x)", -3.14, 3.14, n=10)
    assert len(pts) == 11
    assert all(len(p) == 2 for p in pts)
    # a broken expression degrades to zeros, never raises
    assert sample_expr("does_not_exist(x)", 0, 1, n=2) == [[0.0, 0.0], [0.5, 0.0], [1.0, 0.0]]


def test_normalise_expr_to_points_and_drops_expr() -> None:
    raw = {
        "title": "T", "theme": "math", "slug": "t", "target_duration_seconds": 240,
        "audience": "learners here", "teaching_goal": "goal goal goal goal",
        "style_notes": "dark clean style notes here",
        "scenes": [{
            "key": "Scene1_x", "title": "Hook", "narration": "word " * 60, "duration_seconds": 30,
            "component": "plot", "props": {"expr": "0.18*x**2", "xRange": [-4, 4], "yRange": [-1, 5]},
        }],
    }
    out = normalize_remotion_blueprint(raw, 240)
    s0 = out["scenes"][0]
    assert s0["component"] == "PlotScene"  # alias coerced
    assert "points" in s0["props"] and "expr" not in s0["props"]
    assert s0["key"] == "Scene1_xEN"


def _wrap_scene(component: str, props: dict, narration: str = None) -> dict:
    return {
        "title": "T", "theme": "cs", "slug": "t", "target_duration_seconds": 240,
        "audience": "learners here", "teaching_goal": "goal goal goal goal",
        "style_notes": "dark clean style notes here",
        "scenes": [{
            "key": "Scene1_x", "title": "Hook",
            "narration": narration or ("Sentence one here. Sentence two here. Sentence three here. " * 4),
            "duration_seconds": 30, "component": component, "props": props,
        }],
    }


def test_normalise_comparison_scene() -> None:
    out = normalize_remotion_blueprint(
        _wrap_scene("comparison", {"left": {"label": "User", "items": ["a", "b"]}, "right": ["x", "y"]}), 240
    )
    s0 = out["scenes"][0]
    assert s0["component"] == "ComparisonScene"  # alias coerced
    assert s0["props"]["left"] == {"label": "User", "items": ["a", "b"]}
    assert s0["props"]["right"]["label"] == "B" and s0["props"]["right"]["items"] == ["x", "y"]


def test_normalise_layered_and_timeline_records() -> None:
    layered = normalize_remotion_blueprint(
        _wrap_scene("layers", {"layers": ["Application", {"label": "Kernel", "sub": "ring 0"}, {"name": "Hardware"}]}), 240
    )["scenes"][0]
    assert layered["component"] == "LayeredSystemScene"
    assert layered["props"]["layers"] == [
        {"label": "Application"}, {"label": "Kernel", "sub": "ring 0"}, {"label": "Hardware"}
    ]
    timeline = normalize_remotion_blueprint(
        _wrap_scene("timeline", {"steps": [{"title": "BIOS"}, "Boot"]}), 240
    )["scenes"][0]
    assert timeline["component"] == "TimelineScene"
    assert timeline["props"]["steps"] == [{"label": "BIOS"}, {"label": "Boot"}]


def test_normalise_terminal_and_empty_fallbacks() -> None:
    term = normalize_remotion_blueprint(_wrap_scene("shell", {"cmd": "ls -la", "output": "a\nb"}), 240)["scenes"][0]
    assert term["component"] == "TerminalScene"
    assert term["props"]["command"] == "ls -la" and term["props"]["output"] == "a\nb"
    # garbage/empty props must still yield renderable, non-empty structure
    empty = normalize_remotion_blueprint(_wrap_scene("comparison", {}), 240)["scenes"][0]
    assert empty["props"]["left"]["items"] and empty["props"]["right"]["items"]
    bad_layers = normalize_remotion_blueprint(_wrap_scene("layers", {"layers": "nonsense"}), 240)["scenes"][0]
    assert bad_layers["props"]["layers"]  # fell back to narration-derived layers


def test_normalise_memory_flow_bar_counter() -> None:
    mem = normalize_remotion_blueprint(
        _wrap_scene("memory", {"cells": [{"label": "0x00", "highlight": True}, "0x08", {"label": "0x10", "sub": "PTE"}], "cols": 9}), 240
    )["scenes"][0]
    assert mem["component"] == "MemoryScene"
    assert mem["props"]["cells"][0] == {"label": "0x00", "highlight": True}
    assert mem["props"]["cells"][1] == {"label": "0x08"}
    assert mem["props"]["cols"] == 6  # clamped 1..6

    flow = normalize_remotion_blueprint(_wrap_scene("packet", {"stages": [{"label": "lib"}, "trap", {"name": "kernel"}]}), 240)["scenes"][0]
    assert flow["component"] == "FlowScene"
    assert flow["props"]["stages"] == [{"label": "lib"}, {"label": "trap"}, {"label": "kernel"}]

    bar = normalize_remotion_blueprint(_wrap_scene("bars", {"bars": [{"label": "read", "value": "12"}, {"label": "write", "value": 8}]}), 240)["scenes"][0]
    assert bar["component"] == "BarChartScene"
    assert bar["props"]["bars"] == [{"label": "read", "value": 12.0}, {"label": "write", "value": 8.0}]

    cnt = normalize_remotion_blueprint(_wrap_scene("metric", {"value": "1000000", "suffix": "/s", "label": "syscalls"}), 240)["scenes"][0]
    assert cnt["component"] == "CounterScene"
    assert cnt["props"]["value"] == 1000000.0 and cnt["props"]["suffix"] == "/s"


def test_labels_are_clipped_at_a_word_never_mid_word() -> None:
    long_label = "Llama-3.3-70B · dérive seule, sans top-attention ni correction RoPE"
    bar = normalize_remotion_blueprint(
        _wrap_scene("bars", {"bars": [{"label": "Qwen3-32B · dérive seule", "value": 81}, {"label": long_label, "value": 87}]}), 240
    )["scenes"][0]
    labels = [b["label"] for b in bar["props"]["bars"]]
    # A normal label is kept whole (the renderer fits it); a pathological one
    # ends on a whole word + ellipsis, never "Qwen3-32B · déri".
    assert labels[0] == "Qwen3-32B · dérive seule"
    assert labels[1].endswith("…") and len(labels[1]) <= 40
    assert long_label.startswith(labels[1][:-1])
    assert labels[1][:-1].split()[-1] in long_label.split()
    fig = normalize_remotion_blueprint(
        _wrap_scene("figure", {"figure_id": "fig_01", "callouts": ["A"], "caption": "mot " * 60}), 240
    )["scenes"][0]
    assert len(fig["props"]["caption"]) <= 160 and fig["props"]["caption"].endswith("mot…")


def test_grouped_bar_chart_normalisation_and_validation() -> None:
    from video_api.pipeline.remotion_blueprint import _items_count, validate_scene_payload

    props = {
        "groups": ["Qwen3-32B", "GLM-4-9B", "Llama-3.3-70B"],
        "series": [
            {"label": "Dérive seule", "values": [81, "86", 87]},
            {"label": "Top-attention", "values": [95, 97, 97], "color": "#22D3EE"},
            {"label": "incomplete", "values": [1]},
        ],
        "bars": [{"label": "ignored", "value": 1}],
        "unit": " % ",
    }
    bar = normalize_remotion_blueprint(_wrap_scene("bars", props), 240)["scenes"][0]
    assert "bars" not in bar["props"]
    assert bar["props"]["groups"] == ["Qwen3-32B", "GLM-4-9B", "Llama-3.3-70B"]
    assert bar["props"]["series"] == [
        {"label": "Dérive seule", "values": [81.0, 86.0, 87.0]},
        {"label": "Top-attention", "values": [95.0, 97.0, 97.0], "color": "#22D3EE"},
    ]
    assert bar["props"]["unit"] == "%"
    # One beat per group, not per bar.
    assert _items_count("BarChartScene", bar["props"]) == 3
    errors = validate_scene_payload(
        {"component": "BarChartScene", "narration": "word " * 30, "props": {"groups": ["a"], "series": [{"label": "x", "values": [1]}]}}
    )
    assert any("grouped BarChartScene" in e for e in errors)
    # An unusable grouped shape falls back to plain bars.
    plain = normalize_remotion_blueprint(
        _wrap_scene("bars", {"groups": ["a"], "series": "x", "bars": [{"label": "a", "value": 1}, {"label": "b", "value": 2}]}), 240
    )["scenes"][0]
    assert "series" not in plain["props"] and len(plain["props"]["bars"]) == 2


def test_dark_colours_are_lifted_to_read_on_dark_themes() -> None:
    from video_api.pipeline.remotion_blueprint import _luminance, _readable_color

    diagram = normalize_remotion_blueprint(
        _wrap_scene(
            "diagram",
            {
                "nodes": [
                    {"id": "a", "label": "Préfixe", "x": -3, "y": 0, "color": "#1e3a8a"},
                    {"id": "b", "label": "Suffixe", "x": 3, "y": 0, "color": "#3A86FF"},
                ],
                "edges": [{"from": "a", "to": "b", "color": "#000"}],
                "accent": "#7f1d1d",
            },
        ),
        240,
    )["scenes"][0]["props"]
    lifted = diagram["nodes"][0]["color"]
    assert lifted != "#1e3a8a"
    r, g, b = (int(lifted[i:i + 2], 16) / 255 for i in (1, 3, 5))
    assert _luminance(r, g, b) >= 0.115 and b > r  # still blue
    # A palette-hint hex becomes its theme token, so it follows the art direction.
    assert diagram["nodes"][1]["color"] == "var(--c-user, #3A86FF)"
    assert diagram["edges"][0]["color"] != "#000" and diagram["accent"] != "#7f1d1d"
    assert _readable_color("var(--c-user)") == "var(--c-user)" and _readable_color("red") == "red"


def test_normalise_new_scenes_empty_fallbacks() -> None:
    # garbage/empty props must still yield renderable structure (never crash render)
    mem = normalize_remotion_blueprint(_wrap_scene("memory", {"cells": "nope"}), 240)["scenes"][0]
    assert mem["props"]["cells"]  # fell back to address cells
    bar = normalize_remotion_blueprint(_wrap_scene("bars", {}), 240)["scenes"][0]
    assert bar["props"]["bars"] and all("value" in b for b in bar["props"]["bars"])
    cnt = normalize_remotion_blueprint(_wrap_scene("counter", {}), 240)["scenes"][0]
    assert isinstance(cnt["props"]["value"], float)


def test_normalise_quote_scene() -> None:
    out = normalize_remotion_blueprint(
        _wrap_scene("quote", {"quote": "Virtual memory is a useful lie.", "author": "Tanenbaum"}), 240
    )["scenes"][0]
    assert out["component"] == "QuoteScene"  # alias coerced
    assert out["props"]["quote"] == "Virtual memory is a useful lie."
    assert out["props"]["author"] == "Tanenbaum"


def test_normalise_quote_scene_empty_fallback() -> None:
    out = normalize_remotion_blueprint(_wrap_scene("QuoteScene", {}), 240)["scenes"][0]
    # empty quote degrades to a renderable BulletScene, never a blank frame
    assert out["component"] == "BulletScene"
    assert out["props"]["bullets"]


def test_normalise_split_focus_scene() -> None:
    out = normalize_remotion_blueprint(
        _wrap_scene(
            "split",
            {
                "title": "Cause and effect",
                "left": {"kind": "code", "code": "x = 1\n", "lang": "python"},
                "right": {"kind": "bullets", "bullets": ["a", "b"]},
            },
        ),
        240,
    )["scenes"][0]
    assert out["component"] == "SplitFocusScene"
    assert out["props"]["left"]["kind"] == "code"
    assert out["props"]["right"]["kind"] == "bullets"
    assert out["props"]["right"]["bullets"] == ["a", "b"]


def test_normalise_split_focus_plot_expr_to_points() -> None:
    out = normalize_remotion_blueprint(
        _wrap_scene(
            "SplitFocusScene",
            {
                "left": {"kind": "plot", "expr": "x", "xRange": [-2, 2], "yRange": [-2, 2]},
                "right": {"kind": "formula", "formulas": ["y = x"]},
            },
        ),
        240,
    )["scenes"][0]
    assert out["component"] == "SplitFocusScene"
    assert "points" in out["props"]["left"] and "expr" not in out["props"]["left"]
    assert out["props"]["right"]["formulas"] == ["y = x"]


def test_normalise_split_focus_invalid_panel_fallback() -> None:
    out = normalize_remotion_blueprint(
        _wrap_scene("split", {"left": {"kind": "image", "src": "x"}, "right": {}}), 240
    )["scenes"][0]
    # no valid bounded panel -> degrade to BulletScene
    assert out["component"] == "BulletScene"
    assert out["props"]["bullets"]


def test_normalise_zoom_narrative_scene() -> None:
    out = normalize_remotion_blueprint(
        _wrap_scene(
            "zoom",
            {
                "canvas": [
                    {"id": "a", "label": "Process", "x": -3, "y": 1, "detail": "PID, state"},
                    {"id": "b", "label": "Kernel", "x": 3, "y": -1},
                    {"id": "c", "label": "Hardware", "x": 0, "y": -2.5},
                ],
                "path": ["a", "b", "x-unknown"],
            },
        ),
        240,
    )["scenes"][0]
    assert out["component"] == "ZoomNarrativeScene"
    assert [n["id"] for n in out["props"]["canvas"]] == ["a", "b", "c"]
    # unknown id dropped, unvisited "c" appended -> every id visited once
    assert out["props"]["path"] == ["a", "b", "c"]
    assert -6 <= out["props"]["canvas"][0]["x"] <= 6


def test_normalise_zoom_narrative_too_few_items_fallback() -> None:
    out = normalize_remotion_blueprint(
        _wrap_scene("ZoomNarrativeScene", {"canvas": [{"id": "a", "label": "x"}]}), 240
    )["scenes"][0]
    assert out["component"] == "BulletScene"
    assert out["props"]["bullets"]


def test_normalise_network_map_scene_layout_is_deterministic() -> None:
    raw = _wrap_scene(
        "network",
        {
            "nodes": [{"id": "a", "label": "A"}, {"id": "b", "label": "B"}, {"id": "c", "label": "C"}],
            "links": [{"a": "a", "b": "b"}, {"a": "b", "b": "z-missing"}],
        },
    )
    out1 = normalize_remotion_blueprint(raw, 240)["scenes"][0]
    out2 = normalize_remotion_blueprint(raw, 240)["scenes"][0]
    assert out1["component"] == "NetworkMapScene"
    # positions assigned, in-bounds, deterministic
    assert all(-6 <= n["x"] <= 6 and -3 <= n["y"] <= 3 for n in out1["props"]["nodes"])
    assert [(n["x"], n["y"]) for n in out1["props"]["nodes"]] == [(n["x"], n["y"]) for n in out2["props"]["nodes"]]
    # link to a missing node id dropped
    assert out1["props"]["links"] == [{"a": "a", "b": "b"}]


def test_normalise_network_map_empty_fallback() -> None:
    out = normalize_remotion_blueprint(_wrap_scene("NetworkMapScene", {"nodes": []}), 240)["scenes"][0]
    assert out["component"] == "BulletScene"
    assert out["props"]["bullets"]


def test_new_archetypes_registered_and_advertised() -> None:
    from video_api.schemas import REMOTION_PALETTE
    from video_api.pipeline.remotion_blueprint import _PALETTE_LINE

    registry_src = (REMOTION_DIR / "src" / "registry.ts").read_text()
    for name in ("QuoteScene", "SplitFocusScene", "ZoomNarrativeScene", "NetworkMapScene"):
        assert name in REMOTION_PALETTE, f"{name} missing from REMOTION_PALETTE"
        assert f"{name}:" in registry_src, f"{name} missing from registry.ts"
        assert name in _PALETTE_LINE, f"{name} missing from the LLM palette prompt"


def test_art_direction_themes_parity() -> None:
    """The Python art-direction enum must match the THEMES keys in tokens.ts and
    be advertised to the LLM, so a chosen palette always has a TS counterpart."""
    import re
    from video_api.schemas import REMOTION_THEMES
    from video_api.pipeline.remotion_blueprint import REMOTION_SYSTEM_PROMPT, REMOTION_OUTLINE_PROMPT

    tokens = (REMOTION_DIR / "src" / "style" / "tokens.ts").read_text(encoding="utf-8")
    block = re.search(r"export const THEMES = \{(.*?)\n\} satisfies", tokens, re.DOTALL)
    assert block, "THEMES object not found in tokens.ts"
    ts_themes = set(re.findall(r"^\s{2}(\w+):", block.group(1), re.MULTILINE))
    assert ts_themes == set(REMOTION_THEMES), (
        f"theme mismatch — tokens.ts={sorted(ts_themes)} vs REMOTION_THEMES={sorted(REMOTION_THEMES)}"
    )
    assert "default" in REMOTION_THEMES, "the 'default' palette must exist (no-regression baseline)"
    for name in REMOTION_THEMES:
        assert name in REMOTION_SYSTEM_PROMPT, f"{name} missing from the single-pass prompt"
        assert name in REMOTION_OUTLINE_PROMPT, f"{name} missing from the outline prompt"


def test_normalize_forces_requested_target_duration() -> None:
    # Regression: a model echoing its own target_duration_seconds (e.g. 240)
    # must not shift the duration/scene-count gates away from the job's request
    # (a 120s job then dies on "3-5 minute videos need at least 8 scenes").
    raw = _wrap_scene("BulletScene", {"bullets": ["a", "b"]})
    raw["target_duration_seconds"] = 240
    assert normalize_remotion_blueprint(raw, 120)["target_duration_seconds"] == 120


def test_art_direction_clamped_to_known_theme() -> None:
    raw = _wrap_scene("BulletScene", {"bullets": ["a", "b"]})
    raw["art_direction"] = "not-a-real-theme"
    assert normalize_remotion_blueprint(raw, 240)["art_direction"] == "default"
    raw["art_direction"] = "synthwave"
    assert normalize_remotion_blueprint(raw, 240)["art_direction"] == "synthwave"


def test_materialize_threads_theme_into_video_json(tmp_path) -> None:
    bp = fake_remotion_blueprint("Explain page tables", "cs", 240).model_copy(
        update={"art_direction": "blueprint"}
    )
    video_dir = RemotionMaterializer(_settings()).materialize(bp, tmp_path)
    smap = json.loads((video_dir / "scenes_map.json").read_text())
    assert smap["theme"] == "blueprint"


def test_normalise_narration_field_aliases() -> None:
    raw = {
        "title": "T", "slug": "t", "scenes": [
            {"key": "Scene1_a", "title": "A", "text": "spoken via text field", "component": "bullet"}
        ],
    }
    out = normalize_remotion_blueprint(raw, 240)
    assert out["scenes"][0]["narration"] == "spoken via text field"
    assert out["scenes"][0]["component"] == "BulletScene"


# --------------------------------------------------------------------------- #
# Materializer + build_video_json
# --------------------------------------------------------------------------- #
def test_materialize_writes_contract(tmp_path) -> None:
    bp = fake_remotion_blueprint("Explain page tables", "cs", 240)
    workspace_assets = tmp_path / "assets"
    workspace_assets.mkdir()
    (workspace_assets / "diagram.png").write_bytes(b"job-local-asset")
    video_dir = RemotionMaterializer(_settings()).materialize(bp, tmp_path)
    for name in [
        "segments_en.json",
        "scenes_map.json",
        "build_video_json.py",
        "render_en.sh",
        "assemble_en.sh",
        "generate_voice_en.py",
    ]:
        assert (video_dir / name).exists(), name
    validate_remotion_video_source(video_dir)
    # render script targets the silent mp4 + uses remotion render
    render = (video_dir / "render_en.sh").read_text()
    assert "remotion render" in render
    assert f"final/{bp.slug}-en-silent.mp4" in render
    # speed knobs from Settings are pinned on the render command
    assert '--concurrency="75%"' in render
    assert '--x264-preset="faster"' in render
    assert '--jpeg-quality="${JPEG_QUALITY}"' in render
    assert 'PUBLIC_DIR="${VIDEO_DIR}/remotion_public"' in render
    assert '--public-dir="${PUBLIC_DIR}"' in render
    assert '${REMOTION_DIR}/public' not in render
    assert "unset \"$name\"" in render and "*KEY*" in render
    subprocess.run(["bash", "-n", str(video_dir / "render_en.sh")], check=True)
    public_jobs = list((video_dir / "remotion_public" / "job-assets").iterdir())
    assert len(public_jobs) == 1
    assert (public_jobs[0] / "diagram.png").read_bytes() == b"job-local-asset"
    assemble = (video_dir / "assemble_en.sh").read_text()
    assert 'AUDIO="${AUDIO:-audio/en/voiceover_en.wav}"' in assemble
    assert "-c:a aac" in assemble
    assert "-b:a 192k" in assemble


def test_segments_and_scenes_map_key_parity(tmp_path) -> None:
    bp = fake_remotion_blueprint("x", "cs", 240)
    video_dir = RemotionMaterializer(_settings()).materialize(bp, tmp_path)
    seg = {s["key"] for s in json.loads((video_dir / "segments_en.json").read_text())["segments"]}
    smap = {s["key"] for s in json.loads((video_dir / "scenes_map.json").read_text())["scenes"]}
    assert seg == smap == {s.key for s in bp.scenes}


def test_build_video_json_frames_from_durations(tmp_path) -> None:
    bp = fake_remotion_blueprint("x", "cs", 240)
    video_dir = RemotionMaterializer(_settings()).materialize(bp, tmp_path)
    smap = json.loads((video_dir / "scenes_map.json").read_text())
    (video_dir / "audio" / "en").mkdir(parents=True, exist_ok=True)
    (video_dir / "audio" / "en" / "durations.json").write_text(
        json.dumps({s["key"]: 3.0 for s in smap["scenes"]})
    )
    subprocess.run([sys.executable, "build_video_json.py"], cwd=video_dir, check=True, capture_output=True)
    video = json.loads((video_dir / "video.json").read_text())
    assert video["embedAudio"] is False
    assert len(video["scenes"]) == len(bp.scenes)
    assert video["scenes"][0]["durationInFrames"] == 90  # 3.0s * 30fps (default render_fps)


def test_build_video_json_floors_missing_duration(tmp_path) -> None:
    bp = fake_remotion_blueprint("x", "cs", 240)
    video_dir = RemotionMaterializer(_settings()).materialize(bp, tmp_path)
    (video_dir / "audio" / "en").mkdir(parents=True, exist_ok=True)
    (video_dir / "audio" / "en" / "durations.json").write_text("{}")  # no durations
    subprocess.run([sys.executable, "build_video_json.py"], cwd=video_dir, check=True, capture_output=True)
    video = json.loads((video_dir / "video.json").read_text())
    assert all(s["durationInFrames"] >= 30 for s in video["scenes"])  # MIN_FRAMES (== render_fps)


def test_build_video_json_passes_global_subtitles_and_editorial_profiles(tmp_path) -> None:
    settings = Settings(
        repo_root=REPO_ROOT,
        fake_llm=True,
        caption_mode="full",
        transition_profile="editorial",
    )
    bp = fake_remotion_blueprint("x", "cs", 240)
    video_dir = RemotionMaterializer(settings).materialize(bp, tmp_path)
    smap = json.loads((video_dir / "scenes_map.json").read_text())
    audio = video_dir / "audio" / "en"
    audio.mkdir(parents=True, exist_ok=True)
    (audio / "durations.json").write_text(json.dumps({s["key"]: 3.0 for s in smap["scenes"]}))
    # The global subtitle cue list (pipeline/captions.py -> subtitles.json) must be
    # carried verbatim into video.json as a top-level `subtitles` array.
    cue = {"start": 0.1, "end": 0.9, "lines": [[{"text": "Kernel", "start": 0.1, "end": 0.4}]]}
    (video_dir / "subtitles.json").write_text(json.dumps({"cues": [cue]}))
    subprocess.run([sys.executable, "build_video_json.py"], cwd=video_dir, check=True, capture_output=True)
    video = json.loads((video_dir / "video.json").read_text())
    assert video["captionMode"] == "full"
    assert video["transitionProfile"] == "editorial"
    assert video["subtitles"][0]["lines"][0][0]["text"] == "Kernel"


def test_materialize_carries_rtl_direction_from_language(tmp_path) -> None:
    """Arabic/Hebrew/Persian jobs render RTL end to end.

    Chromium lays flex rows out left-to-right by default, so a sentence split
    across elements (word-by-word reveals, captions, label rows) shows its words
    reversed. The language must therefore reach video.json as `direction`.
    """
    settings = Settings(repo_root=REPO_ROOT, fake_llm=True, voice_language="ar")
    bp = fake_remotion_blueprint("x", "cs", 240)
    video_dir = RemotionMaterializer(settings).materialize(bp, tmp_path)
    smap = json.loads((video_dir / "scenes_map.json").read_text())
    assert smap["direction"] == "rtl"
    (video_dir / "audio" / "en").mkdir(parents=True, exist_ok=True)
    (video_dir / "audio" / "en" / "durations.json").write_text(
        json.dumps({s["key"]: 3.0 for s in smap["scenes"]})
    )
    subprocess.run([sys.executable, "build_video_json.py"], cwd=video_dir, check=True, capture_output=True)
    assert json.loads((video_dir / "video.json").read_text())["direction"] == "rtl"


def test_materialize_defaults_to_ltr_direction(tmp_path) -> None:
    video_dir = RemotionMaterializer(_settings()).materialize(
        fake_remotion_blueprint("x", "cs", 240), tmp_path
    )
    smap = json.loads((video_dir / "scenes_map.json").read_text())
    assert smap["direction"] == "ltr"


# --------------------------------------------------------------------------- #
# Custom -> palette fallback
# --------------------------------------------------------------------------- #
def test_fallback_custom_to_palette(tmp_path) -> None:
    bp = fake_remotion_blueprint("x", "cs", 240).model_dump()
    bp["scenes"][2]["component"] = "Custom"
    bp["scenes"][2]["visual_intent"] = "draw a page table mapping"
    blueprint = RemotionBlueprint.model_validate(bp)
    custom_key = blueprint.scenes[2].key
    assert blueprint.scenes[2].is_custom

    video_dir = RemotionMaterializer(_settings()).materialize(blueprint, tmp_path)
    fallback_custom_to_palette(video_dir, blueprint, {custom_key})
    smap = json.loads((video_dir / "scenes_map.json").read_text())
    entry = next(s for s in smap["scenes"] if s["key"] == custom_key)
    assert entry["component"] == "BulletScene"
    assert entry["custom"] is False
    assert entry["props"]["bullets"]


# --------------------------------------------------------------------------- #
# Scene-coder static guards
# --------------------------------------------------------------------------- #
def test_scene_coder_accepts_valid_component() -> None:
    # NOTE: this only exercises the string-level allow-list. Whether the imported
    # symbols actually resolve is covered by `test_lib_barrel_*` +
    # `test_remotion_project_typechecks` (the previously-missing guard that let
    # the dead `../../lib` barrel ship unnoticed).
    code = (
        'import React from "react";\n'
        'import { useCurrentFrame } from "remotion";\n'
        'import { AbsoluteFill, colors, tailFade } from "../../lib";\n'
        'export const Scene3_LimitEN: React.FC<any> = ({ dur }) => {\n'
        '  const f = useCurrentFrame();\n'
        '  return <AbsoluteFill style={{ opacity: tailFade(f / dur) }} />;\n'
        '};\n'
    )
    _validate_static(code, "Scene3_LimitEN")  # should not raise


@pytest.mark.parametrize(
    "snippet, key",
    [
        ('export const Scene1_xEN: React.FC<any> = () => { fetch("/x"); return null; };', "Scene1_xEN"),
        ('export const Scene1_xEN: React.FC<any> = () => { eval("1"); return null; };', "Scene1_xEN"),
        ('import fs from "fs";\nexport const Scene1_xEN: React.FC<any> = () => null;', "Scene1_xEN"),
        ('import x from "./secret";\nexport const Scene1_xEN: React.FC<any> = () => null;', "Scene1_xEN"),
    ],
)
def test_scene_coder_rejects_forbidden(snippet: str, key: str) -> None:
    with pytest.raises(ValueError):
        _validate_static(snippet, key)


def test_scene_coder_requires_exact_export_name() -> None:
    code = 'export const WrongName: React.FC<any> = () => null;'
    with pytest.raises(ValueError):
        _validate_static(code, "Scene1_xEN")


def test_scene_coder_isolates_wave_tsconfig_and_public_dir(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    remotion_dir = tmp_path / "remotion"
    other_job = remotion_dir / "src" / "jobScenes" / "other_job"
    other_job.mkdir(parents=True)
    (other_job / "Broken.tsx").write_text("this is deliberately invalid", encoding="utf-8")
    (remotion_dir / "tsconfig.json").write_text(
        json.dumps({"compilerOptions": {"strict": True}, "include": ["src"]}),
        encoding="utf-8",
    )
    public_dir = tmp_path / "job" / "remotion_public"
    (public_dir / "job-assets" / "job_a").mkdir(parents=True)
    (public_dir / "job-assets" / "job_a" / "asset.png").write_bytes(b"asset")

    candidates = {
        "Scene2_BEN": "export const Scene2_BEN: React.FC<any> = () => null;",
        "Scene1_AEN": "export const Scene1_AEN: React.FC<any> = () => null;",
    }
    scenes = {
        key: SimpleNamespace(props={"title": key})
        for key in candidates
    }
    observed: dict[str, object] = {}

    def fake_run(cmd, **kwargs):
        if "tsc" in cmd:
            project = Path(cmd[cmd.index("--project") + 1])
            observed["project"] = project
            observed["tsconfig"] = json.loads(project.read_text(encoding="utf-8"))
        if "still" in cmd:
            observed.setdefault("stills", []).append(cmd)
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(subprocess, "run", fake_run)

    errors = _batch_smoke_check(
        candidates,
        scenes,
        remotion_dir,
        public_dir,
        timeout=30,
    )

    assert errors == {}
    tsconfig = observed["tsconfig"]
    assert tsconfig == {
        "extends": "../../../tsconfig.json",
        "files": ["Scene1_AEN.tsx", "Scene2_BEN.tsx"],
        "include": [],
    }
    assert "Broken.tsx" not in json.dumps(tsconfig)
    assert not Path(observed["project"]).exists()
    stills = observed["stills"]
    assert len(stills) == 2
    assert all(f"--public-dir={public_dir.resolve()}" in command for command in stills)


def test_custom_scene_skill_router_selects_domain_guidance() -> None:
    class Scene:
        title = "A page table walk"
        visual_intent = "Move an address through memory mappings and show the terminal command"
        narration = "The kernel translates each virtual address before accessing memory."

    selected = _select_scene_skills(Scene())
    assert selected[0] == "narrative_motion"
    assert "memory_model" in selected
    assert "code_terminal" in selected


# --------------------------------------------------------------------------- #
# Custom-scene import surface: the `../../lib` barrel
# --------------------------------------------------------------------------- #
def test_lib_barrel_exists() -> None:
    assert (REMOTION_DIR / "src" / "lib.ts").exists(), (
        "remotion/src/lib.ts is the ONLY import surface Custom scenes may use; "
        "without it every Custom scene fails tsc and falls back to BulletScene"
    )


def test_lib_barrel_exports_promised_symbols() -> None:
    import re

    text = (REMOTION_DIR / "src" / "lib.ts").read_text(encoding="utf-8")
    exported: set[str] = set()
    for block in re.findall(r"export\s*(?:type\s*)?\{([^}]*)\}", text):
        for raw in block.split(","):
            name = raw.strip().split(" as ")[0].strip()
            if name:
                exported.add(name)
    missing = [s for s in _PROMISED_LIB_EXPORTS if s not in exported]
    assert not missing, f"lib.ts barrel is missing promised exports: {missing}"


def test_remotion_project_typechecks() -> None:
    """`tsc --noEmit` over the whole Remotion project: proves lib.ts compiles and
    every palette/catalog/scene file is type-correct. Auto-skips when the Node
    toolchain isn't present (local Python-only runs); always runs in the Docker
    `test` image, which installs node + node_modules."""
    import shutil

    if shutil.which("npx") is None or not (REMOTION_DIR / "node_modules").exists():
        pytest.skip("Node toolchain / node_modules not available")
    result = subprocess.run(
        ["npx", "--no-install", "tsc", "--noEmit"],
        cwd=REMOTION_DIR,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr


_ANIM_CHECK = r"""
const ts = require("typescript"), fs = require("fs"), assert = require("assert");
require.extensions[".ts"] = (m, f) => m._compile(ts.transpileModule(fs.readFileSync(f, "utf8"),
  { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 } }).outputText, f);
const a = require("./src/style/anim.ts"), c = require("./src/style/camera.ts");
// Windows built from late cues collapse or reverse: a step, never a throw.
assert.strictEqual(a.beat(0.95, 0.96, 0.95), 0);
assert.strictEqual(a.appear(0.97, 0.96, 0.96), 1);
assert.strictEqual(a.tailFade(1, 1), 0);
// A missing cue (NaN / undefined bound) must still throw, so the scene is repaired.
assert.throws(() => a.beat(0.5, NaN, 0.6));
assert.throws(() => a.appear(0.5, undefined, 0.6));
// A palette camera move lasts 0.8 s whatever the scene length.
for (const dur of [900, 9000]) assert.ok(Math.abs(c.moveHalf(dur, 30) * 2 * dur - 24) < 1e-9);
// Cue camera: wide below two shots; zoom bounded; ends on the wide shot.
const stage = { width: 1920, top: 116, bottom: 1016 };
assert.deepStrictEqual(c.followShots([{ at: 0.5, rect: [0, 300, 100, 100] }], [], 1800, 30, stage, 2.2), []);
for (const cues of [[0.1, 0.3, 0.5], [0.86, 0.87, 0.88], [0.5, 0.2, 0.95, 0.99]]) {
  const shots = cues.map((at, i) => ({ at, rect: [100 + 500 * i, 400, 200, 120] }));
  const keys = c.followShots(shots, shots, 1800, 30, stage, 2.2);
  assert.ok(keys.length >= 1);
  assert.deepStrictEqual(keys[keys.length - 1].cam, c.WIDE);
  for (let p = 0; p <= 1; p += 0.01) {
    const cam = c.cameraAt(p, keys, c.camHalf(1800));
    assert.ok(cam.s >= 1 && cam.s <= 2.2, JSON.stringify(cam));
  }
}
// A lone small box near the top edge is centred in the band, never cut.
const lone = c.frameSubject([800, 130, 300, 120], [[800, 130, 300, 120]], stage, 2.2);
assert.ok(Math.abs(lone.x + lone.s * 950 - 960) < 1 && Math.abs(lone.y + lone.s * (190 - 116) - 450) < 1, JSON.stringify(lone));
// A neighbour the frame would cross is either fully in or fully out.
const boxes = [[800, 500, 300, 120], [1180, 500, 300, 120]];
const cam = c.frameSubject(boxes[0], boxes, stage, 2.2);
const view = [-cam.x / cam.s, stage.top - cam.y / cam.s, 1920 / cam.s, 900 / cam.s];
for (const b of boxes) {
  const inX = b[0] >= view[0] && b[0] + b[2] <= view[0] + view[2];
  const outX = b[0] >= view[0] + view[2] || b[0] + b[2] <= view[0];
  assert.ok(cam.s === 1 || inX || outX, JSON.stringify({ cam, b }));
}
// Wide shot: sparse content is enlarged (bounded) and stays whole in view;
// content that already spans the band keeps the identity camera.
const few = [[700, 400, 500, 70], [700, 500, 500, 70]];
const base = c.baseShot(few, stage);
const bv = [-base.x / base.s, stage.top - base.y / base.s, 1920 / base.s, 900 / base.s];
assert.ok(base.s > 1.3 && base.s <= 1.7, JSON.stringify(base));
for (const b of few) assert.ok(b[0] >= bv[0] && b[1] >= bv[1] && b[0] + b[2] <= bv[0] + bv[2] && b[1] + b[3] <= bv[1] + bv[3]);
assert.strictEqual(c.baseShot([[60, 400, 1800, 200]], stage), c.WIDE);
// Framings start from it and the scene ends on it.
const fewShots = few.map((rect, i) => ({ at: 0.2 + 0.4 * i, rect }));
const fk = c.followShots(fewShots, fewShots, 1800, 30, stage, 2.2, base);
assert.deepStrictEqual(fk[fk.length - 1].cam, base);
for (const k of fk) assert.ok(k.cam.s >= base.s, JSON.stringify(k));
"""


def test_remotion_cue_windows_never_throw() -> None:
    """A cue near the end of a scene used to build a decreasing interpolation
    range, which makes Remotion throw and fails the whole render."""
    import shutil

    if shutil.which("node") is None or not (REMOTION_DIR / "node_modules" / "typescript").exists():
        pytest.skip("Node toolchain / node_modules not available")
    result = subprocess.run(["node", "-e", _ANIM_CHECK], cwd=REMOTION_DIR, capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr


# --------------------------------------------------------------------------- #
# Engine selection
# --------------------------------------------------------------------------- #
def test_make_engine_selects_remotion() -> None:
    settings = Settings(repo_root=REPO_ROOT, render_engine="remotion", fake_llm=True)
    engine = make_engine(settings, LLMClient(settings))
    assert isinstance(engine, RemotionEngine)
    assert engine.name == "remotion"


def test_make_engine_selects_manim_on_request() -> None:
    settings = Settings(repo_root=REPO_ROOT, render_engine="manim")
    engine = make_engine(settings, LLMClient(settings))
    assert isinstance(engine, ManimEngine)


def test_make_engine_unknown_or_empty_falls_back_to_remotion() -> None:
    for value in ("bogus", ""):
        settings = Settings(repo_root=REPO_ROOT, render_engine=value, fake_llm=True)
        assert isinstance(make_engine(settings, LLMClient(settings)), RemotionEngine)


def test_readable_colours_untouched_and_theme_tokens_pass_through() -> None:
    from video_api.pipeline.remotion_blueprint import _readable_color

    assert _readable_color("#4CC9F0") == "#4CC9F0"  # already readable on dark
    assert _readable_color("var(--c-kernel, #FFBE0B)") == "var(--c-kernel, #FFBE0B)"
    assert _readable_color("#ffbe0b") == "var(--c-kernel, #FFBE0B)"


def test_paper_theme_darkens_pale_colours() -> None:
    from video_api.pipeline.remotion_blueprint import _MAX_LUMINANCE_ON_LIGHT, _luminance

    raw = _wrap_scene(
        "diagram",
        {
            "nodes": [
                {"id": "a", "label": "Pale", "x": -3, "y": 0, "color": "#FFD166"},
                {"id": "b", "label": "Ink", "x": 3, "y": 0, "color": "#1e3a8a"},
            ],
            "edges": [{"from": "a", "to": "b"}],
        },
    )
    raw["art_direction"] = "paper"
    out = normalize_remotion_blueprint(raw, 240)
    assert out["art_direction"] == "paper"
    nodes = out["scenes"][0]["props"]["nodes"]
    pale = nodes[0]["color"]
    assert pale != "#FFD166"
    r, g, b = (int(pale[i:i + 2], 16) / 255 for i in (1, 3, 5))
    assert _luminance(r, g, b) <= _MAX_LUMINANCE_ON_LIGHT
    # Dark ink already reads on paper: it is NOT lightened as on the dark themes.
    assert nodes[1]["color"] == "#1e3a8a"


def test_cold_open_turns_opening_title_card_into_hook() -> None:
    from video_api.pipeline.remotion_blueprint import enforce_cold_open

    outline = [
        {"key": "Scene1_IntroEN", "component": "TitleScene", "goal": "Introduce FairMEC."},
        {"key": "Scene2_ProblemEN", "component": "ComparisonScene", "goal": "The conflict."},
    ]
    assert enforce_cold_open(outline) is True
    assert outline[0]["component"] == "QuoteScene"
    assert "Cold open" in outline[0]["goal"] and "Introduce FairMEC." in outline[0]["goal"]
    assert outline[1]["component"] == "ComparisonScene"
    # Idempotent, and a hook that is already visual is left alone.
    assert enforce_cold_open(outline) is False
    assert enforce_cold_open([{"component": "TitleScene"}]) is False  # nothing to open on


def test_two_pass_keeps_outline_art_direction_and_cold_open(monkeypatch) -> None:
    """Regression: the outline's art_direction was dropped between the outline
    and the final blueprint, so every two-pass video rendered in `default`."""
    from video_api.pipeline.remotion_blueprint import fake_remotion_blueprint

    settings = Settings(fake_llm=True)
    client = LLMClient(settings)
    fake = fake_remotion_blueprint("Explain derivatives", "math", 240)
    outline = {
        "title": fake.title,
        "theme": fake.theme,
        "slug": fake.slug,
        "subject_area": "math",
        "difficulty": "intro",
        "audience": fake.audience,
        "teaching_goal": fake.teaching_goal,
        "learning_objectives": fake.learning_objectives,
        "style_notes": fake.style_notes,
        "art_direction": "paper",
        "scenes": [
            {"key": sc.key, "component": sc.component, "duration_seconds": sc.duration_seconds, "goal": "g"}
            for sc in fake.scenes
        ],
    }
    assert outline["scenes"][0]["component"] == "TitleScene"
    seen: dict = {}
    monkeypatch.setattr(client, "_complete", lambda *a, **k: json.dumps(outline))

    def write_scenes(_client, _prompt, _outline, outline_scenes, _degradations, **_kwargs):
        seen["components"] = [sc["component"] for sc in outline_scenes]
        return [sc.model_dump() for sc in fake.scenes]

    monkeypatch.setattr(client, "_write_remotion_scenes", write_scenes)
    blueprint = client._generate_remotion_two_pass(None, "Explain derivatives", "math", 240)
    assert blueprint.art_direction == "paper"
    assert seen["components"][0] == "QuoteScene"


def test_theme_swatches_match_tokens() -> None:
    """The colours GET /v1/capabilities advertises for previews must be the
    renderer's real palette values."""
    import re
    from video_api.schemas import REMOTION_THEME_SWATCHES, REMOTION_THEMES

    tokens = (REMOTION_DIR / "src" / "style" / "tokens.ts").read_text(encoding="utf-8")
    default_block = re.search(r"const DEFAULT_PALETTE = \{(.*?)\} as const", tokens, re.DOTALL).group(1)
    palettes = {"default": dict(re.findall(r'(\w+): "(#[0-9A-Fa-f]{6})"', default_block))}
    themes_block = re.search(r"export const THEMES = \{(.*?)\n\} satisfies", tokens, re.DOTALL).group(1)
    for name, body in re.findall(r"^\s{2}(\w+): \{ (bg:.*?) \},?$", themes_block, re.MULTILINE):
        palettes[name] = dict(re.findall(r'(\w+): "(#[0-9A-Fa-f]{6})"', body))
    assert set(REMOTION_THEME_SWATCHES) == set(REMOTION_THEMES)
    for name, swatch in REMOTION_THEME_SWATCHES.items():
        palette = palettes[name]
        assert swatch["bg"] == palette["bg"], name
        assert swatch["panel"] == palette["panel"], name
        assert swatch["text"] == palette["text"], name
        assert swatch["accents"] == [palette[k] for k in ("user", "kernel", "success", "purple")], name


def test_requested_art_direction_overrides_llm_choice_and_rereads_colours() -> None:
    from video_api.pipeline.remotion_blueprint import (
        _MAX_LUMINANCE_ON_LIGHT,
        _luminance,
        apply_art_direction,
        fake_remotion_blueprint,
    )

    blueprint = fake_remotion_blueprint("Explain derivatives", "math", 240)
    assert blueprint.art_direction == "default"
    # A pale LLM colour, readable on the dark palette the LLM picked.
    blueprint.scenes[1].props["accent"] = "#FFD166"
    assert apply_art_direction(blueprint, "auto") is False
    assert blueprint.art_direction == "default"
    assert apply_art_direction(blueprint, "paper") is True
    assert blueprint.art_direction == "paper"
    pale = blueprint.scenes[1].props["accent"]
    r, g, b = (int(pale[i:i + 2], 16) / 255 for i in (1, 3, 5))
    assert _luminance(r, g, b) <= _MAX_LUMINANCE_ON_LIGHT
    with pytest.raises(ValueError):
        apply_art_direction(blueprint, "neon")


def test_art_direction_prompt_has_no_preference() -> None:
    """Under "auto" the LLM chooses freely: palettes are listed alphabetically
    and nothing steers it (no document->paper rule, no 'default if unsure')."""
    from video_api.pipeline.remotion_blueprint import REMOTION_OUTLINE_PROMPT, REMOTION_SYSTEM_PROMPT
    from video_api.schemas import REMOTION_THEMES

    enum = " | ".join(sorted(REMOTION_THEMES))
    for prompt in (REMOTION_SYSTEM_PROMPT, REMOTION_OUTLINE_PROMPT):
        assert f'"art_direction": "{enum}"' in prompt
        rule = prompt[prompt.index("ART DIRECTION"):]
        rule = rule[: rule.index("entire blueprint")]
        assert "production_context.art_direction" in rule
        assert "research_context" not in rule and "if unsure" not in rule.lower()
        assert "none is preferred" in rule
