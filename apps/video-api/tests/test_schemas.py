from __future__ import annotations

import pytest
from pydantic import ValidationError

from video_api.pipeline.llm import fake_blueprint
from video_api.schemas import VideoBlueprint, VideoCreateRequest


def test_fake_blueprint_validates() -> None:
    blueprint = fake_blueprint("Explain derivatives", "math")
    assert isinstance(blueprint, VideoBlueprint)
    assert blueprint.scenes[0].key == "Scene1_HookEN"
    assert blueprint.target_duration_seconds == 240
    assert len(blueprint.scenes) == 8
    assert blueprint.subject_area == "math"
    assert blueprint.difficulty == "intro"
    assert blueprint.learning_objectives
    assert {scene.layout for scene in blueprint.scenes} >= {"concept_map", "equation_transform", "graph_plot"}


def test_scene_keys_must_be_ordered() -> None:
    data = fake_blueprint("Explain derivatives").model_dump()
    data["scenes"][1]["key"] = "Scene9_WrongEN"
    with pytest.raises(ValidationError):
        VideoBlueprint.model_validate(data)


def test_default_length_blueprints_need_enough_scenes() -> None:
    data = fake_blueprint("Explain derivatives").model_dump()
    with pytest.raises(ValidationError, match="at least 8 scenes"):
        VideoBlueprint.model_validate(data | {"scenes": data["scenes"][:3]})


def test_video_create_request_normalizes_european_language_aliases() -> None:
    request = VideoCreateRequest(prompt="Explique les syscalls Linux clairement", language="fr-FR")

    assert request.language == "fr"


def test_video_create_request_rejects_unknown_language() -> None:
    with pytest.raises(ValidationError, match="unsupported language"):
        VideoCreateRequest(prompt="Explain the kernel scheduler", language="zz")


def test_scene_count_follows_target_duration() -> None:
    from video_api.pipeline.remotion_blueprint import fake_remotion_blueprint
    from video_api.schemas import RemotionBlueprint

    long_video = fake_remotion_blueprint("Explain derivatives", "math", 600)
    assert len(long_video.scenes) >= 20
    data = long_video.model_dump()
    with pytest.raises(ValidationError, match="needs at least 20 scenes"):
        RemotionBlueprint.model_validate(data | {"scenes": data["scenes"][:12]})


def test_manim_scene_count_keeps_the_single_call_ceiling() -> None:
    # Manim writes the whole blueprint in one LLM answer: 9-14 scenes at 10 min.
    data = fake_blueprint("Explain derivatives", "math", 600).model_dump()
    assert len(data["scenes"]) == 9
    extra = [scene | {"key": f"Scene{10 + i}_ExtraEN"} for i, scene in enumerate(data["scenes"][:6])]
    with pytest.raises(ValidationError, match="at most 14 scenes"):
        VideoBlueprint.model_validate(data | {"scenes": data["scenes"] + extra})


def test_scene_count_bounds_are_feasible_for_every_duration() -> None:
    from video_api import timing
    from video_api.config import Settings
    from video_api.pipeline.llm import LLMClient

    client = LLMClient(Settings(fake_llm=True))
    for target in range(20, 901):
        lower = max(10, int(target * 0.75))
        for cap, longest in ((None, timing.MAX_SCENE_SECONDS), (timing.MANIM_SCENE_CAP, 75)):
            policy = client._duration_policy(target, cap)
            low, high = policy["scene_count"]["min"], policy["scene_count"]["max"]
            accepted = timing.manim_scene_range(target, accepted=True) if cap else timing.accepted_scene_count_range(target)
            assert accepted[0] <= low <= high <= accepted[1], (target, cap)
            assert accepted[0] * longest >= lower, (target, cap)  # the smallest accepted count can fill it
            if cap:
                assert round(target / ((low + high) // 2)) <= 75, target  # "about N seconds each"
        if target % 20 == 0:
            fake_blueprint("Explain derivatives", "math", target)  # validates
