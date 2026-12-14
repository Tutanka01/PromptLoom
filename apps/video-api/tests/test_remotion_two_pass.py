import re
from pathlib import Path

from video_api.pipeline.llm import _rescale_outline_durations, _safe_int
from video_api.pipeline.remotion_blueprint import (
    ICON_NAMES,
    normalize_remotion_blueprint,
    validate_scene_payload,
)

REMOTION_DIR = Path(__file__).resolve().parents[3] / "apps" / "video-api" / "remotion"


NARRATION = (
    "A system call is the doorway into the kernel. When a program needs to read a file, "
    "it cannot touch the disk directly. Instead it asks the kernel, which checks permissions "
    "and performs the read on the program's behalf before returning the data."
)


def _scene(component: str, props: dict, beats: list | None = None) -> dict:
    return {
        "key": "Scene2_CoreEN",
        "title": "Core idea",
        "component": component,
        "narration": NARRATION,
        "props": props,
        "beats": beats or [],
    }


def test_validate_rejects_empty_list_props() -> None:
    errors = validate_scene_payload(_scene("BulletScene", {"bullets": []}))
    assert any("bullets" in e for e in errors)


def test_validate_rejects_placeholder_code() -> None:
    errors = validate_scene_payload(_scene("CodeScene", {"code": "# code"}))
    assert any("code" in e for e in errors)


def test_validate_rejects_placeholder_command() -> None:
    errors = validate_scene_payload(_scene("TerminalScene", {"command": "echo hello"}))
    assert any("command" in e for e in errors)


def test_validate_rejects_plot_without_expr_or_points() -> None:
    errors = validate_scene_payload(_scene("PlotScene", {"xRange": [-4, 4]}))
    assert any("expr" in e for e in errors)


def test_validate_rejects_anchor_not_in_narration() -> None:
    errors = validate_scene_payload(
        _scene(
            "BulletScene",
            {"bullets": ["doorway into the kernel", "checks permissions"]},
            beats=[{"anchor": "doorway into the kernel"}, {"anchor": "photosynthesis in plants"}],
        )
    )
    assert any("photosynthesis" in e for e in errors)


def test_validate_rejects_anchor_count_drift() -> None:
    errors = validate_scene_payload(
        _scene(
            "BulletScene",
            {"bullets": ["a", "b", "c", "d"]},
            beats=[{"anchor": "doorway into the kernel"}],
        )
    )
    assert any("anchors" in e for e in errors)


def test_validate_requires_beats_on_multi_item_scene() -> None:
    errors = validate_scene_payload(
        _scene("BulletScene", {"bullets": ["doorway", "permissions", "returns data"]})
    )
    assert any("without beats" in e for e in errors)


def test_validate_accepts_complete_scene() -> None:
    errors = validate_scene_payload(
        _scene(
            "BulletScene",
            {"bullets": ["the doorway", "checks permissions", "returns the data"]},
            beats=[
                {"anchor": "doorway into the kernel"},
                {"anchor": "checks permissions"},
                {"anchor": "returning the data"},
            ],
        )
    )
    assert errors == []


def test_normalize_records_degradations_for_placeholders() -> None:
    data = {
        "title": "T",
        "scenes": [
            {
                "key": "Scene1_AEN",
                "title": "A",
                "narration": NARRATION,
                "component": "FormulaScene",
                "props": {},
            },
            {
                "key": "Scene2_BEN",
                "title": "B",
                "narration": NARRATION,
                "component": "TerminalScene",
                "props": {"command": "strace -e trace=read cat notes.txt"},
            },
        ],
    }
    coerced = normalize_remotion_blueprint(data, 240)
    degradations = coerced["degradations"]
    assert any("FormulaScene" in d for d in degradations)
    # The terminal scene had a real command: no degradation recorded for it.
    assert not any("Scene2_BEN" in d for d in degradations)


def test_rescale_outline_durations_into_window() -> None:
    scenes = [{"duration_seconds": 10} for _ in range(8)]  # 80s for a 240s target
    for sc in scenes:
        sc["duration_seconds"] = max(12, min(90, sc["duration_seconds"]))
    _rescale_outline_durations(scenes, 240)
    planned = sum(sc["duration_seconds"] for sc in scenes)
    assert 180 <= planned <= 300


def test_rescale_outline_durations_noop_when_in_window() -> None:
    scenes = [{"duration_seconds": 30} for _ in range(8)]  # 240s for 240s target
    _rescale_outline_durations(scenes, 240)
    assert all(sc["duration_seconds"] == 30 for sc in scenes)


def test_safe_int() -> None:
    assert _safe_int("42", 0) == 42
    assert _safe_int(31.7, 0) == 31
    assert _safe_int("nope", 7) == 7
    assert _safe_int(None, 7) == 7


def test_icon_allowlist_matches_tsx() -> None:
    """The Python mirror must equal the keys of ICONS in catalog/Icon.tsx —
    otherwise the prompt advertises icons the renderer silently drops."""
    source = (REMOTION_DIR / "src" / "catalog" / "Icon.tsx").read_text(encoding="utf-8")
    body = source.split("const ICONS", 1)[1].split("};", 1)[0]
    tsx_names = set(re.findall(r'^\s+"?([a-z][a-z-]*)"?:', body, re.MULTILINE))
    assert tsx_names == set(ICON_NAMES)


def test_unknown_icons_are_dropped() -> None:
    data = {
        "title": "T",
        "scenes": [
            {
                "key": "Scene1_AEN",
                "title": "A",
                "narration": NARRATION,
                "component": "BulletScene",
                "props": {
                    "bullets": ["one", "two"],
                    "icons": ["cpu", "definitely-not-an-icon"],
                },
            }
        ],
    }
    coerced = normalize_remotion_blueprint(data, 240)
    assert coerced["scenes"][0]["props"]["icons"] == ["cpu", None]


def test_transition_normalized() -> None:
    data = {
        "title": "T",
        "scenes": [
            {
                "key": "Scene1_AEN",
                "title": "A",
                "narration": NARRATION,
                "component": "BulletScene",
                "props": {"bullets": ["one", "two"]},
                "transition": "Slide-Left",
            },
            {
                "key": "Scene2_BEN",
                "title": "B",
                "narration": NARRATION,
                "component": "BulletScene",
                "props": {"bullets": ["one", "two"]},
                "transition": "spin-3d",
            },
        ],
    }
    coerced = normalize_remotion_blueprint(data, 240)
    assert coerced["scenes"][0]["transition"] == "slide-left"
    assert coerced["scenes"][1]["transition"] == "auto"


def test_density_cap_rejected() -> None:
    errors = validate_scene_payload(
        _scene("BulletScene", {"bullets": [f"item {i}" for i in range(9)]})
    )
    assert any("too dense" in e for e in errors)


# --- pacing: anchors spread, short labels, scene count -----------------------

LONG_NARRATION = (
    "Every program needs the kernel sooner or later. The first step is the system call "
    "itself, a controlled doorway. Next the CPU switches into kernel mode and the kernel "
    "checks permissions on your behalf. It then asks the driver for the data on disk. "
    "Finally the bytes travel back up to your program, which resumes exactly where it paused."
)


def _long_scene(beats: list[str], bullets: list[str] | None = None) -> dict:
    return {
        "key": "Scene2_CoreEN",
        "title": "Core idea",
        "component": "BulletScene",
        "narration": LONG_NARRATION,
        "props": {"bullets": bullets or ["System call", "Kernel mode", "Driver reads disk"]},
        "beats": [{"anchor": anchor} for anchor in beats],
    }


def test_validate_rejects_anchors_bunched_at_the_start() -> None:
    errors = validate_scene_payload(
        _long_scene(["Every program needs the kernel", "sooner or later", "the system call itself"])
    )
    assert any("picture stops changing" in e for e in errors)


def test_validate_accepts_anchors_reaching_the_end() -> None:
    errors = validate_scene_payload(
        _long_scene(["the system call itself", "kernel checks permissions", "the bytes travel back up"])
    )
    assert errors == []


def test_validate_accepts_a_natural_closing_sentence_after_the_last_anchor() -> None:
    # Last anchor at ~62 % of the narration: about 12 s of speech remain after it.
    narration = (
        "Every time a process touches memory, the CPU translates a virtual address into a physical one. "
        "First, the TLB is checked, a tiny cache of recent translations. "
        "If it misses, the hardware walks the page table, four levels deep on x86-64. "
        "When the page is not present, the kernel takes a page fault and loads it from disk. "
        "Finally, the permission bits decide whether the access is allowed at all. "
        "These five steps happen billions of times per second, so every cycle saved here matters, "
        "and that is exactly why the next scene looks at huge pages."
    )
    scene = {
        "key": "Scene2_TranslationEN",
        "title": "Address translation",
        "component": "BulletScene",
        "narration": narration,
        "props": {"bullets": ["Virtual address", "TLB lookup", "Page-table walk", "Page fault", "Permission check"]},
        "beats": [
            {"anchor": a}
            for a in [
                "translates a virtual address", "the TLB is checked", "walks the page table",
                "takes a page fault", "the permission bits decide",
            ]
        ],
    }
    assert validate_scene_payload(scene) == []


def test_validate_rejects_sentence_labels() -> None:
    sentence = "The CPU switches into kernel mode and then the kernel checks every single permission it needs"
    errors = validate_scene_payload(
        _long_scene(
            ["the system call itself", "kernel checks permissions", "the bytes travel back up"],
            bullets=["System call", sentence, "Bytes travel back"],
        )
    )
    assert any("is a sentence" in e for e in errors)


def test_label_length_counts_characters_for_unspaced_scripts() -> None:
    from video_api.pipeline.remotion_blueprint import _label_too_long

    assert not _label_too_long("系统调用进入内核")
    assert _label_too_long("当程序需要读取文件时它不能直接访问磁盘而是请求内核代为完成")
    # Arabic is spaced: counted in words like English.
    assert not _label_too_long("استدعاء النظام باب النواة")
    # Operators and numbers are not words.
    assert not _label_too_long("a = b + c - d * e / f + g")
    assert not _label_too_long("Le noyau alloue une page physique à la demande de l'utilisateur")


def test_validate_retries_quote_and_split_focus_without_content() -> None:
    assert any("props.quote" in e for e in validate_scene_payload(_scene("QuoteScene", {})))
    split = validate_scene_payload(_scene("SplitFocusScene", {"left": {"kind": "code", "code": "x = 1"}}))
    assert any("SplitFocusScene" in e for e in split)


def test_fallback_labels_are_short_and_recorded() -> None:
    from video_api.pipeline.remotion_blueprint import _bullets_from_narration

    bullets = _bullets_from_narration(LONG_NARRATION, 3)
    assert all(len(b.rstrip("…").split()) <= 5 for b in bullets)
    data = {
        "title": "T",
        "scenes": [
            {"key": "Scene1_AEN", "title": "A", "narration": NARRATION, "component": "ComparisonScene",
             "props": {"left": {"label": "User", "items": ["a", "b"]}, "right": {"label": "Kernel"}}},
        ],
    }
    coerced = normalize_remotion_blueprint(data, 240)
    assert any("right column" in d for d in coerced["degradations"])
    assert all(len(item.rstrip("…").split()) <= 5 for item in coerced["scenes"][0]["props"]["right"]["items"])


def test_normalize_caps_planned_scene_duration() -> None:
    data = {"title": "T", "scenes": [
        {"key": "Scene1_AEN", "title": "A", "narration": NARRATION, "component": "BulletScene",
         "props": {"bullets": ["one", "two"]}, "duration_seconds": 90},
    ]}
    assert normalize_remotion_blueprint(data, 240)["scenes"][0]["duration_seconds"] == 45


def test_duration_policy_scales_scene_count_with_target() -> None:
    from video_api.config import Settings
    from video_api.pipeline.llm import LLMClient

    client = LLMClient(Settings(fake_llm=True))
    assert client._duration_policy(180)["scene_count"] == {"min": 7, "max": 9}
    assert client._duration_policy(300)["scene_count"] == {"min": 12, "max": 15}
    assert client._duration_policy(600)["scene_count"] == {"min": 24, "max": 30}
    assert "24 to 30 scenes" in client._duration_policy(600)["scenes"]


def test_outline_with_too_few_scenes_is_retried_once(monkeypatch) -> None:
    import json

    from video_api.config import Settings
    from video_api.pipeline.llm import LLMClient
    from video_api.pipeline.remotion_blueprint import fake_remotion_blueprint

    client = LLMClient(Settings(fake_llm=True))
    fake = fake_remotion_blueprint("Explain syscalls", "cs", 600)
    outline = {
        "title": fake.title, "theme": fake.theme, "slug": fake.slug, "audience": fake.audience,
        "teaching_goal": fake.teaching_goal, "style_notes": fake.style_notes,
        "scenes": [
            {"key": sc.key, "component": sc.component, "duration_seconds": sc.duration_seconds, "goal": "g"}
            for sc in fake.scenes
        ],
    }
    replies = [json.dumps(outline | {"scenes": outline["scenes"][:9]}), json.dumps(outline)]
    requests: list[dict] = []

    def complete(_client, messages, **_kwargs):
        requests.append(json.loads(messages[-1]["content"]))
        return replies[len(requests) - 1]

    monkeypatch.setattr(client, "_complete", complete)
    monkeypatch.setattr(
        client,
        "_write_remotion_scenes",
        lambda *_a, **_k: [sc.model_dump() for sc in fake.scenes],
    )
    blueprint = client._generate_remotion_two_pass(None, "Explain syscalls", "cs", 600)
    assert len(requests) == 2
    assert "9 scenes" in requests[1]["previous_attempt_error"]
    assert len(blueprint.scenes) == len(fake.scenes)


# --- repairs of long videos stay per scene ------------------------------------

def _repair_client(monkeypatch, **overrides):
    import json

    from video_api.config import Settings
    from video_api.pipeline.llm import LLMClient

    settings = Settings(fake_llm=False, openai_api_key="k", blueprint_scene_attempts=1, **overrides)
    llm = LLMClient(settings)
    monkeypatch.setattr(llm, "_build_client", lambda: None)
    calls: list[tuple[str, dict]] = []

    def complete(_client, messages, *, stage, **_kwargs):
        request = json.loads(messages[-1]["content"])
        calls.append((stage, request))
        previous = dict(request["previous_version"])
        previous["narration"] += " This repaired sentence adds one more concrete example."
        return json.dumps(previous)

    monkeypatch.setattr(llm, "_complete", complete)
    return llm, calls


def test_repair_of_a_30_scene_blueprint_rewrites_one_scene_per_call(monkeypatch) -> None:
    from video_api.pipeline.remotion_blueprint import fake_remotion_blueprint

    master = fake_remotion_blueprint("Explain syscalls", "cs", 900)
    assert len(master.scenes) == 30
    llm, calls = _repair_client(monkeypatch)
    repaired = llm.repair_remotion_blueprint(
        "Explain syscalls", master.model_dump(), "verify failed: video too short", "fr", target_duration_seconds=900
    )
    assert len(calls) == 30
    assert {stage for stage, _ in calls} == {"blueprint_scenes_repair"}
    assert all("scenes" not in request and request["output_language"] == "fr" for _, request in calls)
    assert [s.key for s in repaired.scenes] == [s.key for s in master.scenes]


def test_repair_naming_a_scene_leaves_the_others_identical(monkeypatch) -> None:
    from video_api.pipeline.remotion_blueprint import fake_remotion_blueprint

    from video_api.schemas import RemotionBlueprint

    # A real master went through normalisation once; a repair must not change it again.
    master = RemotionBlueprint.model_validate(
        normalize_remotion_blueprint(fake_remotion_blueprint("Explain syscalls", "cs", 600).model_dump(), 600)
    )
    target = master.scenes[4].key
    llm, calls = _repair_client(monkeypatch)
    repaired = llm.repair_remotion_blueprint(
        "Explain syscalls", master.model_dump(), f"remotion render failed in {target}: TypeError", "en",
        target_duration_seconds=600,
    )
    assert len(calls) == 1 and calls[0][1]["scene"]["key"] == target
    for before, after in zip(master.scenes, repaired.scenes):
        if before.key == target:
            assert after.narration != before.narration
        else:
            assert after.model_dump() == before.model_dump()


def test_repair_of_a_non_narration_error_never_rewrites_narration(monkeypatch) -> None:
    from video_api.pipeline.remotion_blueprint import fake_remotion_blueprint
    from video_api.schemas import RemotionBlueprint

    master = RemotionBlueprint.model_validate(
        normalize_remotion_blueprint(fake_remotion_blueprint("Explain syscalls", "cs", 600).model_dump(), 600)
    )
    target = master.scenes[4].key
    llm, calls = _repair_client(monkeypatch)
    repaired = llm.repair_remotion_blueprint(
        "Explain syscalls", master.model_dump(), f"remotion render failed in {target}: TypeError", "en",
        target_duration_seconds=600, keep_narration=True,
    )
    assert len(calls) == 1
    assert [s.narration for s in repaired.scenes] == [s.narration for s in master.scenes]

    # Naming no scene: no rewrite at all, the next attempt re-runs the failed step.
    unchanged = llm.repair_remotion_blueprint(
        "Explain syscalls", master.model_dump(), "CommandExecutionError: ffmpeg exited 1", "en",
        target_duration_seconds=600, keep_narration=True,
    )
    assert len(calls) == 1
    assert unchanged.model_dump() == master.model_dump()


def test_manim_repair_of_a_non_narration_error_naming_no_scene_is_a_no_op(monkeypatch) -> None:
    from video_api.pipeline.llm import fake_blueprint

    master = fake_blueprint("Explain derivatives", "math", 240)
    llm, calls = _repair_client(monkeypatch)
    repaired = llm.repair_blueprint("p", master.model_dump(), "ffmpeg exited 1", keep_narration=True)
    assert calls == [] and repaired.model_dump() == master.model_dump()


def test_repair_family_comes_from_the_failed_step() -> None:
    from video_api.pipeline.production import _repair_may_change_narration

    assert _repair_may_change_narration(ValueError("x"), "planning")
    assert _repair_may_change_narration(RuntimeError("too short"), "verify_final")
    assert not _repair_may_change_narration(RuntimeError("TypeError"), "render_final")
    assert not _repair_may_change_narration(RuntimeError("bad tsx"), "scene_codegen")
    assert not _repair_may_change_narration(RuntimeError("ffmpeg"), "assemble_final")


def test_repair_without_a_valid_blueprint_replans_through_two_pass(monkeypatch) -> None:
    llm, _ = _repair_client(monkeypatch)
    seen: dict = {}

    def two_pass(*args, repair_error=None, **_kwargs):
        seen["repair_error"] = repair_error
        return "replanned"

    monkeypatch.setattr(llm, "_generate_remotion_two_pass", two_pass)
    assert llm.repair_remotion_blueprint("p", {}, "MotionQualityError: too many bullets", target_duration_seconds=600) == "replanned"
    assert seen["repair_error"].startswith("MotionQualityError")


def test_single_pass_fallback_only_when_it_fits(monkeypatch) -> None:
    import pytest

    llm, _ = _repair_client(monkeypatch)

    def two_pass_fails(*_a, **_k):
        raise ValueError("outline pass returned 2 scenes (< 3)")

    single_pass: list[int] = []
    monkeypatch.setattr(llm, "_generate_remotion_two_pass", two_pass_fails)
    monkeypatch.setattr(llm, "_generate_remotion_single_pass", lambda _c, _p, _t, target, *a, **k: single_pass.append(target))
    with pytest.raises(ValueError, match="outline pass returned"):
        llm.generate_remotion_blueprint("p", "cs", 600)
    assert single_pass == []
    llm.generate_remotion_blueprint("p", "cs", 120)
    assert single_pass == [120]
