from __future__ import annotations

import math
import re

# ---------------------------------------------------------------------------
# Single source of truth for duration / narration accounting.
#
# Three layers must agree on "how long will this video be":
#   1. schemas.VideoBlueprint  -> pre-flight check on the LLM blueprint (cheap)
#   2. pipeline.verify.verify_mp4 -> final gate on the rendered MP4 (expensive)
#   3. pipeline.llm prompt      -> guidance handed to the model
#
# Keeping the formulas here guarantees the invariant:
#   a blueprint that PASSES validation will produce a video that CLEARS the gate.
# Previously the pre-flight check (0.55 x target, 155 wpm) was looser than the
# final gate (0.75 x target), so blueprints validated, rendered short, then got
# rejected after the costly TTS + Manim render.
# ---------------------------------------------------------------------------

DEFAULT_TARGET_DURATION_SECONDS = 240
DEFAULT_MIN_DURATION_SECONDS = 180

# Words per minute used to translate a narration script into an estimated spoken
# duration. The local TTS (Chatterbox non-turbo) speaks deliberately slowly, so a
# slightly high WPM makes this estimate a CONSERVATIVE LOWER BOUND on the real
# audio length: if the estimate clears the gate, the rendered audio will too.
ESTIMATION_WPM = 160

_WORD_RE = re.compile(r"\b[\w'-]+\b")

# Visual pacing: a new scene every 20-25 s whatever the length. A fixed 8-12
# scenes made a 10-minute video change composition only once a minute.
SCENE_SECONDS_SHORTEST = 20
SCENE_SECONDS_LONGEST = 25
MAX_SCENE_SECONDS = 45


def scene_count_range(
    target_duration_seconds: int,
    shortest: int = SCENE_SECONDS_SHORTEST,
    longest: int = SCENE_SECONDS_LONGEST,
) -> tuple[int, int]:
    """(min, max) scene count giving one scene every *shortest*-*longest* seconds.

    The prompt asks for the default 20-25 s window; the blueprint schema accepts
    a wider one (``accepted_scene_count_range``)."""
    low = max(3, target_duration_seconds // longest)
    return low, max(low, math.ceil(target_duration_seconds / shortest))


# Manim plans the whole blueprint in one LLM call (no per-scene pass): past ~14
# scenes the answer outgrows VIDEO_API_LLM_MAX_TOKENS, so its scene count keeps
# the historic 8-14 ceiling and long Manim videos keep longer scenes.
MANIM_SCENE_CAP = (8, 14)
# SceneSpec accepts Manim scenes up to 75 s; the planner is asked for at most
# 70 s so "about N seconds each" never exceeds what the schema accepts.
MANIM_MAX_SCENE_SECONDS = 75
MANIM_PLANNED_SCENE_SECONDS = 70


def capped_scene_range(
    scene_range: tuple[int, int], cap: tuple[int, int] | None, min_scenes: int = 0
) -> tuple[int, int]:
    """*scene_range* under *cap*, but never below *min_scenes* (the count long
    scenes need to fill the target)."""
    if cap is None:
        return scene_range
    low = max(min(scene_range[0], cap[0]), min_scenes)
    return low, max(low, min(scene_range[1], cap[1]))


def manim_scene_range(target_duration_seconds: int, accepted: bool = False) -> tuple[int, int]:
    """Manim scene count: the prompt's range, or with *accepted* the schema's.

    The 8-14 ceiling alone made 802 s+ infeasible (8 x 75 s < 0.75 x target);
    the floor is the count whose longest scenes still fill the target."""
    if accepted:
        floor = math.ceil(target_duration_seconds * 0.75 / MANIM_MAX_SCENE_SECONDS)
        return capped_scene_range(accepted_scene_count_range(target_duration_seconds), MANIM_SCENE_CAP, floor)
    floor = math.ceil(target_duration_seconds / MANIM_PLANNED_SCENE_SECONDS)
    return capped_scene_range(scene_count_range(target_duration_seconds), MANIM_SCENE_CAP, floor)


def accepted_scene_count_range(target_duration_seconds: int) -> tuple[int, int]:
    """Scene counts the blueprint schema accepts: one scene every 12-30 s, wider
    than the prompt's 20-25 s so mild drift does not cost a repair round."""
    return scene_count_range(target_duration_seconds, shortest=12, longest=30)


def word_count(text: str) -> int:
    return len(_WORD_RE.findall(text))


def estimated_spoken_seconds(text: str) -> int:
    """Conservative estimate of how long `text` takes to narrate."""
    return max(1, round(word_count(text) / ESTIMATION_WPM * 60))


def words_for_seconds(seconds: float) -> int:
    """Inverse of `estimated_spoken_seconds`: words needed to fill `seconds`."""
    return max(1, round(seconds * ESTIMATION_WPM / 60))


def minimum_final_duration(
    target_duration_seconds: int,
    default_min_duration_seconds: int = DEFAULT_MIN_DURATION_SECONDS,
) -> int:
    """Lower bound (seconds) the rendered video must clear in `verify_mp4`."""
    if 180 <= target_duration_seconds <= 300:
        return max(default_min_duration_seconds, int(target_duration_seconds * 0.75))
    return max(10, int(target_duration_seconds * 0.75))


def required_narration_seconds(
    target_duration_seconds: int,
    default_min_duration_seconds: int = DEFAULT_MIN_DURATION_SECONDS,
) -> int:
    """Estimated narration a blueprint must contain so the rendered video clears
    the final gate.

    Equal to the gate itself: the conservative WPM, plus the extra wall-clock
    time added by inter-scene holds and fade-outs, provide the safety margin.
    """
    return minimum_final_duration(target_duration_seconds, default_min_duration_seconds)


def required_total_words(
    target_duration_seconds: int,
    default_min_duration_seconds: int = DEFAULT_MIN_DURATION_SECONDS,
) -> int:
    """Total narration words a blueprint must contain across all scenes."""
    return words_for_seconds(
        required_narration_seconds(target_duration_seconds, default_min_duration_seconds)
    )
