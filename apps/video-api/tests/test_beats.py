import json
from pathlib import Path
from types import SimpleNamespace

from video_api.pipeline.beats import CUE_MAX, CUE_MIN, find_anchor, resolve_cues


def _words(text: str, step: float = 0.5) -> list[dict]:
    return [
        {"w": w, "start": round(i * step, 3), "end": round(i * step + 0.4, 3)}
        for i, w in enumerate(text.split())
    ]


def test_find_anchor_exact_match() -> None:
    words = _words("the kernel talks to the hardware on your behalf")
    start = find_anchor(words, "talks to the hardware")
    assert start == 1.0  # word index 2 * 0.5s


def test_find_anchor_tolerates_small_drift() -> None:
    words = _words("a system call is the doorway into the kernel")
    # "the" dropped from the anchor — still close enough.
    start = find_anchor(words, "system call is doorway")
    assert start is not None
    assert start == 0.5


def test_find_anchor_rejects_unrelated_text() -> None:
    words = _words("completely different sentence about photosynthesis")
    assert find_anchor(words, "kernel page tables") is None


def test_find_anchor_normalizes_numbers() -> None:
    words = _words("a sixty four bit address space")
    start = find_anchor(words, "a 64-bit address")
    assert start is not None


def _scene(key: str, beats: list[str]) -> SimpleNamespace:
    return SimpleNamespace(key=key, beats=[SimpleNamespace(anchor=a) for a in beats])


def _setup_video_dir(tmp_path: Path, alignment: dict, durations: dict, scenes: list[dict]) -> None:
    audio_dir = tmp_path / "audio" / "en"
    audio_dir.mkdir(parents=True)
    (audio_dir / "alignment.json").write_text(json.dumps(alignment), encoding="utf-8")
    (audio_dir / "durations.json").write_text(json.dumps(durations), encoding="utf-8")
    (tmp_path / "scenes_map.json").write_text(
        json.dumps({"fps": 30, "scenes": scenes}), encoding="utf-8"
    )


def test_resolve_cues_injects_into_scenes_map(tmp_path: Path) -> None:
    narration = "first the request arrives then the kernel processes it and finally a response returns"
    _setup_video_dir(
        tmp_path,
        alignment={"S1": {"words": _words(narration)}},
        durations={"S1": 10.0},
        scenes=[{"key": "S1", "component": "FlowScene", "props": {"title": "T"}}],
    )
    blueprint = SimpleNamespace(
        scenes=[
            _scene(
                "S1",
                [
                    "first the request arrives",
                    "then the kernel processes",
                    "finally a response returns",
                ],
            )
        ]
    )

    cues_by_key = resolve_cues(tmp_path, blueprint)
    assert "S1" in cues_by_key
    cues = cues_by_key["S1"]
    assert len(cues) == 3
    assert all(c is not None for c in cues)
    assert cues == sorted(cues)  # ascending
    assert all(CUE_MIN <= c <= CUE_MAX for c in cues)

    scene_map = json.loads((tmp_path / "scenes_map.json").read_text(encoding="utf-8"))
    assert scene_map["scenes"][0]["props"]["cues"] == cues


def test_resolve_cues_unmatched_anchor_is_null(tmp_path: Path) -> None:
    narration = "the scheduler decides which task runs next"
    _setup_video_dir(
        tmp_path,
        alignment={"S1": {"words": _words(narration)}},
        durations={"S1": 8.0},
        scenes=[{"key": "S1", "component": "BulletScene", "props": {}}],
    )
    blueprint = SimpleNamespace(
        scenes=[_scene("S1", ["the scheduler decides", "totally absent anchor phrase"])]
    )

    cues = resolve_cues(tmp_path, blueprint)["S1"]
    assert cues[0] is not None
    assert cues[1] is None


def test_resolve_cues_forces_ascending_order(tmp_path: Path) -> None:
    # "the kernel" appears twice; the second anchor could match the early
    # occurrence and jump backwards — it must be pinned after the previous cue.
    narration = "the kernel boots first and later the kernel schedules tasks"
    _setup_video_dir(
        tmp_path,
        alignment={"S1": {"words": _words(narration)}},
        durations={"S1": 10.0},
        scenes=[{"key": "S1", "component": "BulletScene", "props": {}}],
    )
    blueprint = SimpleNamespace(
        scenes=[
            _scene(
                "S1",
                ["later the kernel schedules tasks", "the kernel boots first"],
            )
        ]
    )

    cues = resolve_cues(tmp_path, blueprint)["S1"]
    resolved = [c for c in cues if c is not None]
    assert resolved == sorted(resolved)


def test_resolve_cues_missing_alignment_is_noop(tmp_path: Path) -> None:
    audio_dir = tmp_path / "audio" / "en"
    audio_dir.mkdir(parents=True)
    blueprint = SimpleNamespace(scenes=[_scene("S1", ["whatever"])])
    assert resolve_cues(tmp_path, blueprint) == {}


def test_resolve_cues_scene_without_beats_is_skipped(tmp_path: Path) -> None:
    _setup_video_dir(
        tmp_path,
        alignment={"S1": {"words": _words("some words here")}},
        durations={"S1": 5.0},
        scenes=[{"key": "S1", "component": "TitleScene", "props": {}}],
    )
    blueprint = SimpleNamespace(scenes=[SimpleNamespace(key="S1", beats=[])])
    assert resolve_cues(tmp_path, blueprint) == {}
    scene_map = json.loads((tmp_path / "scenes_map.json").read_text(encoding="utf-8"))
    assert "cues" not in scene_map["scenes"][0]["props"]


def test_anchor_position_by_word_and_for_non_latin_scripts() -> None:
    from video_api.pipeline.beats import anchor_in_text, anchor_position

    assert anchor_position("one two three four five six", "five six") == 4 / 6
    arabic = "استدعاء النظام هو باب النواة. لا يمكن للبرنامج لمس القرص مباشرة."
    assert anchor_in_text(arabic, "باب النواة")
    assert anchor_position(arabic, "لمس القرص") > 0.5
    assert not anchor_in_text(arabic, "جملة غير موجودة")


def test_anchor_position_normalises_arabic_and_respects_word_boundaries() -> None:
    from video_api.pipeline.beats import anchor_position

    text = "تبدأ العملية عندما يرسل العميل طلب الاتصال، ثم يرد الخادم بالموافقة."
    plain = anchor_position(text, "يرد الخادم")
    assert plain is not None and plain > 0.3
    assert anchor_position(text, "يَرُدُّ الخادم") == plain  # harakat
    assert anchor_position(text.replace("الخادم", "الخــادم"), "يرد الخادم") == plain  # tatweel
    assert anchor_position(text.replace("الخادم", "ﺍﻟﺨﺎﺩﻡ"), "يرد الخادم") == plain  # presentation forms
    assert anchor_position(text, "ملي") is None  # inside "العملية", not a word
    # Latin words inside Arabic text go through the Arabic search, not position 0.
    mixed = "في البداية نشرح الشبكة ثم في النهاية نذكر بروتوكول TCP بالتفصيل"
    assert anchor_position(mixed, "بروتوكول TCP") > 0.5
    assert anchor_position("في البداية كان كل شيء مختلفا وفي عام 1991 ظهر لينكس", "عام 1991") > 0.5
    # Unspaced scripts match by character; NFKC folds the full-width comma.
    assert anchor_position("内核首先检查页表，然后处理缺页异常。", "页表,然后") is not None


def test_resolve_cues_skips_non_latin_narration(tmp_path: Path) -> None:
    # The aligner keeps only "tcp" from this narration; its time is meaningless.
    _setup_video_dir(
        tmp_path,
        alignment={"S1": {"words": _words("tcp")}},
        durations={"S1": 10.0},
        scenes=[{"key": "S1", "component": "BulletScene", "props": {}}],
    )
    scene = _scene("S1", ["بروتوكول TCP", "يرد الخادم"])
    scene.narration = "في البداية نشرح بروتوكول TCP ثم يرد الخادم"
    assert resolve_cues(tmp_path, SimpleNamespace(scenes=[scene])) == {}
