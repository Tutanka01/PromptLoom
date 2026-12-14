from __future__ import annotations

import json
import logging
import re
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from pydantic import ValidationError

from video_api import llm_usage, timing
from video_api.config import Settings
from video_api.languages import language_name, normalize_language
from video_api.schemas import BeatSpec, RemotionBlueprint, SceneSpec, VideoBlueprint


logger = logging.getLogger(__name__)


SYSTEM_PROMPT = """You produce high-quality STEM educational explainer videos.
Return ONLY a single valid JSON object. No prose, no markdown, no code fences.
The JSON must describe a complete 3-5 minute video blueprint by default.
Every scene must have a key like Scene1_HookEN, Scene2_CoreIdeaEN.
Scene keys keep the EN suffix for renderer compatibility even when the spoken language is not English.
Use the scene count given in duration_policy with enough narration to actually fill the duration.
For a short target, keep the narration tight; never pad a short video to reach a longer format.
Each scene must include duration_seconds, one approved visual primitive, narration text, and 5 to 7 concrete beats unless the scene is very short.
Each beat has: at (a ratio), text_hint (the spoken idea), visual_action (an instruction to the renderer), and label.
label is the SHORT on-screen text that will literally be drawn on a card (<= 40 chars, no trailing period, e.g. "average rate", "let h approach 0"). Never put an instruction like "Reveal the card" in label.
Beat at values must be normalized ratios between 0.0 and 1.0 inside that scene, not seconds or global timestamps.
The voice and image must explain the same idea at the same time.
Plan the explanation from intuition, to mechanism, to transfer or recap. Use precise academic language in the requested output language, but introduce terms before relying on them.
You are planning a blueprint; a separate expert step then authors real, bespoke Manim code for each scene (it can use LaTeX equations, plotted axes/graphs, code blocks, labelled diagrams). So describe CONCRETE, topic-specific visuals, and make scenes look different from one another — avoid making every scene a row of generic cards.
The `layout` field is a SUGGESTED composition family, not a hard constraint: pick the closest of
concept_map, process_flow, layered_system, timeline, equation_transform,
graph_plot, comparison_table, cycle_diagram, spatial_model, recap_map.
In `visual_intent` and each beat's `visual_action`, name the actual objects to draw and how they change (e.g. "write the limit definition in LaTeX, then morph the difference quotient into f'(x)", "plot f(x)=x^2 on axes and draw the tangent at x=2", "highlight line 3 of the loop as the counter increments"). One active idea at a time. Never write vague actions like "make it nice"."""


def _translation_system_prompt(target_language_name: str) -> str:
    return (
        "You are a professional technical translator and localiser for educational "
        f"STEM videos. Translate the requested fields into natural, fluent {target_language_name}, "
        "keeping technical terms correct and introducing them the way a native expert would. "
        "Return ONLY a single valid JSON object with the SAME structure as the input blueprint "
        "(same keys, same arrays, same ordering). No prose, no markdown, no code fences. "
        "Do NOT translate, rename, drop or add JSON keys. Do NOT change scene keys, slugs, "
        "component names, layout names, numbers (durations, beat ratios) or any code/identifier. "
        "Translate only the natural-language values explicitly listed as translatable."
    )


VISUAL_PRIMITIVES = [
    "concept_map",
    "process_flow",
    "layered_system",
    "timeline",
    "equation_transform",
    "graph_plot",
    "comparison_table",
    "cycle_diagram",
    "spatial_model",
    "recap_map",
]

LEGACY_LAYOUT_MAP = {
    "process_pipeline": "process_flow",
    "privilege_boundary": "layered_system",
    "memory_translation": "spatial_model",
    "scheduler_timeline": "timeline",
    "syscall_gate": "process_flow",
    "cpu_registers": "comparison_table",
    "hardware_path": "process_flow",
}

SUBJECT_AREAS = {"math", "physics", "cs", "biology", "chemistry", "engineering", "general_stem"}
DIFFICULTIES = {"intro", "intermediate", "advanced"}
DIFFICULTY_ALIASES = {
    "beginner": "intro",
    "basic": "intro",
    "introductory": "intro",
    "medium": "intermediate",
    "expert": "advanced",
}


_THINK_BLOCK_RE = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
_SCENE_MAP_KEY_RE = re.compile(r"^Scene(\d+)_([A-Za-z0-9]+)(?:EN)?$")


def _strip_reasoning(text: str) -> str:
    """Remove inline <think>...</think> reasoning some models emit before the answer."""
    return _THINK_BLOCK_RE.sub("", text).strip()


def _extract_json_object(text: str) -> dict[str, Any]:
    cleaned = _strip_reasoning(text)
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?", "", cleaned).strip()
        cleaned = re.sub(r"```$", "", cleaned).strip()
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start < 0 or end < start:
        raise ValueError(
            "LLM response did not contain a JSON object "
            f"(response had {len(text)} chars). "
            "If the model is a reasoning model, set VIDEO_API_LLM_ENABLE_THINKING=0."
        )
    return json.loads(cleaned[start : end + 1])


def _few_shot_example() -> dict:
    """One-shot example for the LLM: a full, rule-compliant 240s blueprint.

    Derived from `fake_blueprint` so the example always satisfies the same
    constraints we ask the model to meet (8 scenes, enough narration to clear the
    duration gate). A short, contradictory example would teach the model to write
    too little narration, which is exactly the failure we are fixing.
    """
    example = fake_blueprint("Explain the derivative in calculus", "math").model_dump()
    example["title"] = "The Derivative: Instant Rate of Change"
    example["slug"] = "derivative-instant-rate"
    example["teaching_goal"] = "Explain derivatives through the shrinking-interval intuition."
    example["learning_objectives"] = [
        "Explain average rate of change with two points.",
        "Show how shrinking the interval produces the derivative.",
        "Connect the tangent slope to the limit definition.",
    ]
    return example


def _load_generation_guidelines(settings: Settings) -> str:
    path = settings.repo_root / "apps" / "video-api" / "docs" / "manim-generation-guidelines.md"
    if not path.exists():
        return ""
    return path.read_text(encoding="utf-8")[:4000]


def _beat_ratio(index: int, count: int) -> float:
    return round(0.12 + (0.76 * index / max(1, count - 1)), 3)


def _fallback_slug(value: str) -> str:
    slug = re.sub(r"[^a-zA-Z0-9]+", "-", value.lower()).strip("-")
    return re.sub(r"-+", "-", slug)[:60].strip("-") or "generated-video"


def _normalize_scene_key(value: Any, scene_index: int) -> str:
    raw = str(value or f"Scene{scene_index}_GeneratedEN").strip()
    match = _SCENE_MAP_KEY_RE.match(raw)
    if match:
        suffix = match.group(2)
        return f"Scene{match.group(1)}_{suffix if suffix.endswith('EN') else suffix + 'EN'}"
    return raw


def _scene_sort_key(key: str) -> tuple[int, str]:
    match = _SCENE_MAP_KEY_RE.match(key)
    if match:
        return int(match.group(1)), key
    return 10_000, key


def _scene_map_entries(data: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    entries = [
        (key, value)
        for key, value in data.items()
        if _SCENE_MAP_KEY_RE.match(str(key)) and isinstance(value, dict)
    ]
    return sorted(entries, key=lambda item: _scene_sort_key(item[0]))


def _stringify_style_notes(value: Any) -> Any:
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        parts = []
        for key, item in value.items():
            if isinstance(item, dict):
                rendered = ", ".join(f"{sub_key}={sub_value}" for sub_key, sub_value in item.items())
            elif isinstance(item, list):
                rendered = ", ".join(str(entry) for entry in item)
            else:
                rendered = str(item)
            if rendered.strip():
                parts.append(f"{key}: {rendered}")
        return "; ".join(parts)
    if isinstance(value, list):
        return "; ".join(str(item) for item in value if str(item).strip())
    return value


def _coerce_scene_collection(value: Any) -> Any:
    if not isinstance(value, dict):
        return value
    entries = _scene_map_entries(value)
    if not entries:
        return value
    scenes = []
    for index, (key, scene_data) in enumerate(entries, start=1):
        scene = dict(scene_data)
        scene["key"] = _normalize_scene_key(scene.get("key") or key, index)
        scenes.append(scene)
    logger.warning("llm.coerce.scene_dict_to_list scenes=%d", len(scenes))
    return scenes


def _coerce_repaired_blueprint_shape(
    data: Any,
    previous: Any,
    prompt: str,
    target_duration_seconds: int,
) -> Any:
    if not isinstance(data, dict) or "scenes" in data:
        return data
    scene_entries = _scene_map_entries(data)
    if not scene_entries:
        return data

    previous_data = previous if isinstance(previous, dict) else {}
    repaired: dict[str, Any] = {
        "title": data.get("title") or previous_data.get("title") or "Generated Video",
        "theme": data.get("theme") or previous_data.get("theme") or "general_stem",
        "slug": data.get("slug") or previous_data.get("slug") or _fallback_slug(prompt),
        "target_duration_seconds": (
            data.get("target_duration_seconds")
            or previous_data.get("target_duration_seconds")
            or target_duration_seconds
        ),
        "subject_area": data.get("subject_area") or previous_data.get("subject_area") or data.get("theme") or "general_stem",
        "difficulty": data.get("difficulty") or previous_data.get("difficulty") or "intro",
        "audience": data.get("audience") or previous_data.get("audience") or "STEM learners.",
        "teaching_goal": data.get("teaching_goal") or previous_data.get("teaching_goal") or prompt,
        "learning_objectives": (
            data.get("learning_objectives")
            or previous_data.get("learning_objectives")
            or ["Explain the core idea clearly."]
        ),
        "style_notes": (
            data.get("style_notes")
            or previous_data.get("style_notes")
            or "Dark academic style, stable diagrams, clear arrows, one active concept at a time."
        ),
        "scenes": [],
    }
    for index, (key, scene_data) in enumerate(scene_entries, start=1):
        scene = dict(scene_data)
        scene["key"] = _normalize_scene_key(scene.get("key") or key, index)
        repaired["scenes"].append(scene)
    logger.warning(
        "llm.repair.coerced_scene_map scenes=%d had_previous_metadata=%s",
        len(repaired["scenes"]),
        bool(previous_data),
    )
    return repaired


def _float_or_none(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _normalize_absolute_beat_times(beats: list[Any]) -> list[Any]:
    numeric_times = [_float_or_none(beat.get("at")) if isinstance(beat, dict) else None for beat in beats]
    if not any(value is not None and value > 1.0 for value in numeric_times):
        return beats

    known_times = [value for value in numeric_times if value is not None]
    if not known_times:
        return beats

    start = min(known_times)
    end = max(known_times)
    normalized = []
    for beat_index, beat in enumerate(beats):
        if not isinstance(beat, dict):
            normalized.append(beat)
            continue
        beat_item = dict(beat)
        value = numeric_times[beat_index]
        if value is None or end <= start:
            beat_item["at"] = _beat_ratio(beat_index, len(beats))
        else:
            beat_item["at"] = round(0.12 + (0.76 * (value - start) / (end - start)), 3)
        normalized.append(beat_item)
    return normalized


def _normalize_beat_ratios(beats: list[Any]) -> list[Any]:
    """Keep beat timings valid enough for Pydantic without another LLM repair.

    Models often return useful beat text/actions but put the last ratio around
    0.6. That is not worth a full blueprint repair call: redistribute the beat
    timings across the scene while preserving the beat order and content.
    """
    if not beats:
        return beats
    numeric_times = [_float_or_none(beat.get("at")) if isinstance(beat, dict) else None for beat in beats]
    known_times = [value for value in numeric_times if value is not None]
    needs_redistribution = (
        len(known_times) != len(beats)
        or any(value < 0.0 or value > 1.0 for value in known_times)
        or known_times != sorted(known_times)
        or (known_times and known_times[-1] < 0.75)
    )
    if not needs_redistribution:
        return beats

    normalized = []
    for beat_index, beat in enumerate(beats):
        if not isinstance(beat, dict):
            normalized.append(beat)
            continue
        beat_item = dict(beat)
        beat_item["at"] = _beat_ratio(beat_index, len(beats))
        normalized.append(beat_item)
    logger.warning("llm.coerce.redistributed_beats count=%d", len(beats))
    return normalized


def _coerce_blueprint_shape(data: Any) -> Any:
    if not isinstance(data, dict):
        return data
    coerced = dict(data)
    coerced["target_duration_seconds"] = coerced.get("target_duration_seconds") or coerced.get("duration_seconds") or 240
    subject_area = (
        coerced.get("subject_area")
        or coerced.get("discipline")
        or coerced.get("domain")
        or coerced.get("theme")
        or "general_stem"
    )
    subject_area = str(subject_area).strip().lower().replace("-", "_")
    coerced["subject_area"] = subject_area if subject_area in SUBJECT_AREAS else "general_stem"
    difficulty = str(coerced.get("difficulty") or coerced.get("level") or "intro").strip().lower()
    difficulty = DIFFICULTY_ALIASES.get(difficulty, difficulty)
    coerced["difficulty"] = difficulty if difficulty in DIFFICULTIES else "intro"
    coerced["learning_objectives"] = (
        coerced.get("learning_objectives")
        or coerced.get("objectives")
        or coerced.get("learning_goals")
        or [coerced.get("teaching_goal") or "Explain the core idea clearly."]
    )
    coerced["style_notes"] = _stringify_style_notes(
        coerced.get("style_notes")
        or coerced.get("visual_style")
        or coerced.get("style")
        or "Dark academic style, stable diagrams, clear arrows, one active concept at a time."
    )
    scenes = _coerce_scene_collection(coerced.get("scenes"))
    coerced["scenes"] = scenes
    if not isinstance(scenes, list):
        return coerced

    normalized_scenes = []
    target_duration = int(coerced.get("target_duration_seconds") or 240)
    default_scene_duration = max(18, round(target_duration / max(1, len(scenes))))
    for scene_index, scene in enumerate(scenes, start=1):
        if not isinstance(scene, dict):
            normalized_scenes.append(scene)
            continue
        item = dict(scene)
        item["key"] = _normalize_scene_key(item.get("key") or item.get("class"), scene_index)
        item["title"] = item.get("title") or item.get("name") or f"Scene {scene_index}"
        item["text"] = (
            item.get("text")
            or item.get("narration")
            or item.get("voiceover")
            or item.get("script")
            or item.get("spoken_text")
        )
        item["visual_intent"] = (
            item.get("visual_intent")
            or item.get("visual_plan")
            or item.get("visual_description")
            or item.get("visual")
            or item.get("description")
        )
        layout = item.get("layout") or item.get("visual_layout") or item.get("template") or item.get("scene_type")
        mapped_layout = LEGACY_LAYOUT_MAP.get(layout, layout)
        item["layout"] = (
            mapped_layout
            if mapped_layout in VISUAL_PRIMITIVES
            else VISUAL_PRIMITIVES[(scene_index - 1) % len(VISUAL_PRIMITIVES)]
        )
        item["duration_seconds"] = item.get("duration_seconds") or item.get("target_duration_seconds") or default_scene_duration

        beats = item.get("beats") or item.get("visual_beats") or item.get("beat_sync") or []
        normalized_beats = []
        if isinstance(beats, list):
            count = max(1, len(beats))
            for beat_index, beat in enumerate(beats):
                if not isinstance(beat, dict):
                    normalized_beats.append(beat)
                    continue
                beat_item = dict(beat)
                beat_item["key"] = beat_item.get("key") or f"beat_{beat_index + 1}"
                beat_item["at"] = beat_item.get("at", beat_item.get("time", beat_item.get("ratio")))
                if beat_item["at"] is None:
                    beat_item["at"] = _beat_ratio(beat_index, count)
                beat_item["text_hint"] = (
                    beat_item.get("text_hint")
                    or beat_item.get("spoken_idea")
                    or beat_item.get("narration_hint")
                    or beat_item.get("voiceover")
                    or beat_item.get("text")
                )
                beat_item["visual_action"] = (
                    beat_item.get("visual_action")
                    or beat_item.get("visual")
                    or beat_item.get("action")
                    or beat_item.get("animation")
                    or beat_item.get("screen")
                )
                beat_item["label"] = (
                    beat_item.get("label")
                    or beat_item.get("caption")
                    or beat_item.get("on_screen")
                    or beat_item.get("on_screen_text")
                    or ""
                )
                normalized_beats.append(beat_item)
        item["beats"] = _normalize_beat_ratios(_normalize_absolute_beat_times(normalized_beats))
        normalized_scenes.append(item)
    coerced["scenes"] = normalized_scenes
    return coerced


def _ensure_fake_narration_budget(scenes: list[SceneSpec], required_words: int) -> None:
    """Safety net: append topical sentences round-robin until the canned
    narration clears the duration gate for the chosen target. The curated text
    is normally already long enough; this only kicks in for unusual targets."""
    total = sum(timing.word_count(scene.text) for scene in scenes)
    guard = 0
    while total < required_words and guard < len(scenes) * 50:
        scene = scenes[guard % len(scenes)]
        scene.text = (
            f"{scene.text} Keep this in mind: {scene.title.lower()} stays the focus "
            "while the visual updates one step at a time."
        )
        total = sum(timing.word_count(s.text) for s in scenes)
        guard += 1


def fake_blueprint(
    prompt: str,
    theme: str | None = None,
    target_duration_seconds: int | None = None,
) -> VideoBlueprint:
    target = int(target_duration_seconds or 240)
    return VideoBlueprint(**fake_blueprint_fields(prompt, theme, target, timing.manim_scene_range(target)[0]))


def fake_blueprint_fields(prompt: str, theme: str | None, target: int, min_scenes: int) -> dict[str, Any]:
    """Deterministic blueprint fields with at least *min_scenes* scenes; shared
    by the Manim and Remotion fakes, whose scene-count bounds differ."""
    safe_theme = theme or "general-stem"
    title = "Prompt To Academic Video"
    academic_scene_data = [
        (
            "Scene1_HookEN",
            "The changing quantity",
            "concept_map",
            "Build a concept map from changing quantities to the question of instant rate.",
            "A derivative begins with a simple question: how fast is something changing right now? Not over a whole trip, not across a long experiment, but at one precise input. The idea matters because many academic models are built from changing quantities: position, temperature, concentration, population, and cost. Each of those quantities can speed up or slow down, and a derivative is the tool that measures that local pace precisely.",
            [
                ("question", 0.10, "how fast is something changing", "Reveal the central question."),
                ("now", 0.30, "right now", "Focus a single input point."),
                ("not_average", 0.48, "not over a whole trip", "Dim a long interval and keep the point highlighted."),
                ("examples", 0.68, "position, temperature, concentration", "Reveal example quantity cards around the central idea."),
                ("purpose", 0.88, "models are built from changing quantities", "Connect the examples back to the derivative."),
            ],
        ),
        (
            "Scene2_MechanismEN",
            "Average rate first",
            "process_flow",
            "Show two points, output change, input change, and the secant slope formula.",
            "The easiest starting point is average rate of change. Pick two inputs, measure the change in output, and divide by the change in input. That gives the slope of a secant line. It is useful, but it still describes an interval, so it cannot yet answer what is happening at exactly one point. Still, the average rate is the honest first step, because the instant rate is defined as its limit.",
            [
                ("two_inputs", 0.12, "Pick two inputs", "Place two input points on a graph."),
                ("output_change", 0.30, "change in output", "Draw a vertical delta output marker."),
                ("input_change", 0.48, "change in input", "Draw a horizontal delta input marker."),
                ("slope", 0.66, "slope of a secant line", "Create the secant line through both points."),
                ("interval", 0.88, "still describes an interval", "Bracket the interval and dim the rest of the graph."),
            ],
        ),
        (
            "Scene3_LimitEN",
            "Shrink the interval",
            "spatial_model",
            "Animate the second point approaching the first until the secant becomes tangent.",
            "To get an instant rate, keep one point fixed and slide the second point closer. The secant line rotates as the interval shrinks. If those slopes settle toward a stable value, that value is the derivative at the fixed point. Visually, the secant has become a tangent. The key intuition is that a smooth curve looks more and more like a straight line as you keep zooming in.",
            [
                ("fixed", 0.10, "keep one point fixed", "Pin the first point on the curve."),
                ("slide", 0.28, "slide the second point closer", "Move the second point toward the first."),
                ("rotate", 0.46, "secant line rotates", "Rotate the secant line as the point moves."),
                ("stable", 0.66, "settle toward a stable value", "Show slope values converging."),
                ("tangent", 0.88, "secant has become a tangent", "Replace the secant with a tangent line."),
            ],
        ),
        (
            "Scene4_EquationEN",
            "The limit formula",
            "equation_transform",
            "Transform average rate notation into the derivative limit definition.",
            "The notation writes that shrinking process as a limit. Start with the difference quotient, f of x plus h minus f of x, divided by h. Then let h approach zero. The formula is not a trick; it is the average rate calculation with the interval pushed as small as the function allows. Read aloud, it simply says: take the average slope, then squeeze the interval toward zero width.",
            [
                ("difference", 0.10, "difference quotient", "Reveal the difference quotient."),
                ("fxh", 0.30, "f of x plus h minus f of x", "Highlight the numerator."),
                ("divide", 0.48, "divided by h", "Highlight the denominator as the input interval."),
                ("limit", 0.68, "let h approach zero", "Add the limit operator."),
                ("meaning", 0.88, "average rate calculation", "Connect the equation back to the shrinking interval."),
            ],
        ),
        (
            "Scene5_GraphEN",
            "Reading slope on a graph",
            "graph_plot",
            "Show tangent slopes at positive, zero, and negative regions of a curve.",
            "On a graph, the derivative is the slope of the tangent line. A positive slope means the output is increasing near that input. A negative slope means it is decreasing. A slope near zero means the graph is locally flat. The derivative turns the shape of a curve into a precise number. The same curve can be rising here and falling there, and the derivative records each of those local behaviours.",
            [
                ("tangent", 0.10, "slope of the tangent line", "Draw a tangent line on the curve."),
                ("positive", 0.30, "positive slope", "Move focus to an increasing region."),
                ("negative", 0.50, "negative slope", "Move focus to a decreasing region."),
                ("zero", 0.70, "slope near zero", "Show a nearly flat tangent at the top."),
                ("number", 0.88, "shape of a curve into a precise number", "Reveal slope value labels."),
            ],
        ),
        (
            "Scene6_UnitsEN",
            "Units keep the meaning",
            "comparison_table",
            "Compare example functions with their derivative units and interpretations.",
            "A derivative also carries units. If position is measured in meters and time is measured in seconds, the derivative has units of meters per second. If cost is measured in dollars and output in units produced, the derivative is dollars per unit. The units tell you what kind of rate the number represents. Carrying units along is what turns an abstract slope into a physically meaningful rate you can reason about.",
            [
                ("units", 0.10, "carries units", "Reveal a units comparison table."),
                ("position", 0.30, "meters and seconds", "Highlight the position over time row."),
                ("velocity", 0.48, "meters per second", "Transform the units into meters per second."),
                ("cost", 0.68, "dollars per unit", "Highlight the cost example row."),
                ("meaning", 0.88, "what kind of rate", "Focus the interpretation column."),
            ],
        ),
        (
            "Scene7_WhenItFailsEN",
            "When the derivative fails",
            "cycle_diagram",
            "Cycle through corner, jump, and vertical tangent failure modes.",
            "The derivative exists only when the limiting slope settles down. At a sharp corner, the slope from the left and the slope from the right can disagree. At a jump, the graph does not connect smoothly. At a vertical tangent, the slope can grow without bound. These are not exceptions to memorize; they are cases where the tangent idea breaks. Recognising them early tells you when a smooth-rate model is simply the wrong tool for the data.",
            [
                ("settles", 0.10, "limiting slope settles down", "Show the stable-slope condition."),
                ("corner", 0.30, "sharp corner", "Reveal a corner case."),
                ("jump", 0.50, "At a jump", "Move to a discontinuous jump case."),
                ("vertical", 0.70, "vertical tangent", "Move to a vertical tangent case."),
                ("breaks", 0.88, "tangent idea breaks", "Summarize why each case fails."),
            ],
        ),
        (
            "Scene8_RecapEN",
            "The takeaway",
            "recap_map",
            "Summarize average rate, limit, tangent slope, and academic applications.",
            "The useful mental model is compact: average rate uses two points, the derivative pushes the second point toward the first, and the result is the tangent slope if the limit exists. That single idea connects motion, growth, optimization, and many scientific models. The symbols matter because they preserve the shrinking-interval story. Hold onto that picture, and every later rule of differentiation becomes a shortcut for the same limit.",
            [
                ("average", 0.14, "average rate uses two points", "Show the two-point summary."),
                ("limit", 0.34, "pushes the second point", "Show the limiting process."),
                ("tangent", 0.56, "tangent slope", "Reveal the tangent slope result."),
                ("applications", 0.74, "motion, growth, optimization", "Reveal application cards."),
                ("symbols", 0.88, "shrinking-interval story", "Connect the formula back to the visual story."),
            ],
        ),
    ]
    # Long targets need more scenes than the 8 curated ones: cycle through them.
    scene_count = max(len(academic_scene_data), min_scenes)
    scene_duration = max(24, round(target / scene_count))
    scenes = []
    for index in range(scene_count):
        key, scene_title, layout, visual_intent, text, beats = academic_scene_data[index % len(academic_scene_data)]
        scenes.append(
            SceneSpec(
                key=f"Scene{index + 1}_{key.split('_', 1)[1]}",
                title=scene_title,
                duration_seconds=scene_duration,
                layout=layout,
                visual_intent=visual_intent,
                text=text,
                beats=[
                    BeatSpec(key=beat_key, at=at, text_hint=text_hint, visual_action=visual_action)
                    for beat_key, at, text_hint, visual_action in beats
                ],
            )
        )
    required_words = timing.required_total_words(target)
    if target < 180:
        # Short video: keep just enough scenes to cover the narration budget,
        # then size each scene's planned duration to the target window.
        kept: list[SceneSpec] = []
        words = 0
        for scene in scenes:
            kept.append(scene)
            words += timing.word_count(scene.text)
            if len(kept) >= min_scenes and words >= required_words:
                break
        scenes = kept
        short_duration = min(timing.MAX_SCENE_SECONDS, max(8, round(target / len(scenes))))
        for scene in scenes:
            scene.duration_seconds = short_duration
    # The schema sums per-scene rounded seconds: up to 0.5 s (~1.3 words) lost per scene.
    _ensure_fake_narration_budget(scenes, required_words + 2 * len(scenes))
    return dict(
        title=title,
        theme=safe_theme,
        slug="prompt-to-academic-video",
        target_duration_seconds=target,
        subject_area="math",
        difficulty="intro",
        audience="STEM learners who need a visual, step-by-step explanation.",
        teaching_goal=f"Answer the user prompt with a concise academic explanation: {prompt[:180]}",
        learning_objectives=[
            "Explain the core concept through a concrete visual model.",
            "Connect notation or terminology to the underlying mechanism.",
            "Summarize when the idea applies and where it can fail.",
        ],
        style_notes="Dark academic visual style, stable diagrams, clear arrows, one active concept at a time.",
        scenes=scenes,
    )

def _safe_int(value: Any, default: int) -> int:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


def _rescale_outline_durations(outline_scenes: list[dict], target: int) -> None:
    """Scale planned scene durations into the blueprint's accepted window.

    The Pydantic gate rejects a plan outside [0.75, 1.25] x target; fixing it
    here avoids burning a whole repair round on simple arithmetic drift.
    """
    planned = sum(int(sc["duration_seconds"]) for sc in outline_scenes)
    if planned <= 0:
        return
    lower = max(10, int(target * 0.8))
    upper = int(target * 1.2)
    if lower <= planned <= upper:
        return
    factor = target / planned
    for sc in outline_scenes:
        sc["duration_seconds"] = max(8, min(timing.MAX_SCENE_SECONDS, round(sc["duration_seconds"] * factor)))


_TRANSLATED_HEADER = ("title", "audience", "teaching_goal", "learning_objectives")

# A repair hint can carry a whole render log; it is sent with every scene call.
REPAIR_ERROR_CHARS = 2000
_SCENE_KEY_RE = re.compile(r"Scene\d+_[A-Za-z0-9]+EN")


def _translated_text(scene: dict, candidate: dict, fields: tuple[str, ...]) -> None:
    for field in fields:
        value = candidate.get(field)
        if isinstance(value, str) and value.strip():
            scene[field] = value


def _merge_manim_translation(original: dict, candidate: Any) -> tuple[dict, list[str], list[str]]:
    """Translated text on the master's structure (keys, layout, durations, beat ratios)."""
    key = original.get("key")
    if not isinstance(candidate, dict) or not str(candidate.get("text") or "").strip():
        return original, [f"{key}: return the scene with its translated text"], []
    scene = dict(original)
    _translated_text(scene, candidate, ("title", "text", "visual_intent"))
    beats, original_beats = candidate.get("beats"), original.get("beats") or []
    if not isinstance(beats, list) or len(beats) != len(original_beats):
        return scene, [f"{key}: keep exactly {len(original_beats)} beats"], []
    scene["beats"] = []
    for original_beat, beat in zip(original_beats, beats):
        merged = dict(original_beat)
        if isinstance(beat, dict):
            _translated_text(merged, beat, ("text_hint", "label"))
        scene["beats"].append(merged)
    return scene, [], []


# On-screen text a translation may replace. Everything else (code, commands,
# ids and edge ends, figure_id, numbers, formulas, icons, colours) stays the master's.
_TRANSLATABLE_PROP_KEYS = frozenset({
    "title", "subtitle", "heading", "label", "sub", "text", "caption", "quote", "author", "credit",
    "detail", "figureLabel", "codeTitle", "bullets", "items", "name", "unit", "xLabel", "yLabel",
    "statement", "summary", "note", "description", "question", "answer",
})


def _translated_props(master: Any, candidate: Any, key: str = "") -> Any:
    """The master's props with only translatable strings taken from *candidate*."""
    if isinstance(master, dict):
        if not isinstance(candidate, dict):
            return master
        return {k: _translated_props(v, candidate.get(k), k) for k, v in master.items()}
    if isinstance(master, list):
        if not isinstance(candidate, list) or len(candidate) != len(master):
            return master
        return [_translated_props(m, c, key) for m, c in zip(master, candidate)]
    if isinstance(master, str) and key in _TRANSLATABLE_PROP_KEYS and isinstance(candidate, str) and candidate.strip():
        return candidate
    return master


def _merge_remotion_translation(original: dict, candidate: Any) -> tuple[dict, list[str], list[str]]:
    """Translated narration, props and anchors on the master's structure: same
    component, item count and beat count; anchors verbatim in the narration."""
    from video_api.pipeline.beats import anchor_in_text
    from video_api.pipeline.remotion_blueprint import _items_count

    key = original.get("key")
    if not isinstance(candidate, dict) or not str(candidate.get("narration") or "").strip():
        return original, [f"{key}: return the scene with its translated narration"], []
    scene = dict(original)
    _translated_text(scene, candidate, ("title", "narration", "visual_intent"))
    hard: list[str] = []
    component, props = original.get("component"), candidate.get("props")
    if isinstance(props, dict) and _items_count(component, props) == _items_count(component, original.get("props") or {}):
        scene["props"] = _translated_props(original.get("props") or {}, props)
    else:
        hard.append(f"{key}: keep the same props keys and the same number of items")
    beats, original_beats = candidate.get("beats"), original.get("beats") or []
    if not isinstance(beats, list) or len(beats) != len(original_beats):
        return scene, hard + [f"{key}: keep exactly {len(original_beats)} beats"], []
    scene["beats"] = [
        {**original_beat, "anchor": str(beat.get("anchor") if isinstance(beat, dict) else beat)}
        for original_beat, beat in zip(original_beats, beats)
    ]
    soft = [
        f"{key}: anchor {beat['anchor']!r} is not copied verbatim from the translated narration"
        for beat in scene["beats"]
        if not anchor_in_text(scene["narration"], beat["anchor"])
    ]
    return scene, hard, soft


class LLMConfigurationError(RuntimeError):
    """The provider refused the request itself (key, permission, unknown model
    or URL): no repair attempt can succeed, so the job fails at once."""


class LLMCallBudgetExceeded(LLMConfigurationError):
    """The job used up its LLM call budget: stop instead of looping on repairs.
    A subclass of LLMConfigurationError so every except that lets a provider
    refusal through lets this through too, and the job fails at once."""


def llm_call_budget(target_duration_seconds: int) -> int:
    """LLM calls one job may make: about 10 per planned scene (scene writes
    and their retries, scene code, visual review, over the repair attempts)."""
    return 10 * timing.scene_count_range(target_duration_seconds)[1] + 30


class LLMClient:
    def __init__(self, settings: Settings):
        self.settings = settings
        # Set per job by the pipeline (llm_call_budget); None means unlimited.
        self.call_budget: int | None = None

    def _build_client(self) -> Any:
        from openai import OpenAI

        return OpenAI(
            api_key=self.settings.openai_api_key,
            base_url=self.settings.openai_base_url,
            timeout=self.settings.llm_timeout_seconds,
            max_retries=self.settings.llm_max_retries,
        )

    def _extra_body(self) -> dict[str, Any]:
        """Vendor-specific knobs. Disable hidden reasoning for vLLM/Qwen-style endpoints
        so the whole token/time budget goes to the JSON answer, not to a <think> block."""
        if self.settings.llm_enable_thinking:
            return {}
        return {"chat_template_kwargs": {"enable_thinking": False}}

    def _complete(
        self,
        client: Any,
        messages: list[dict],
        *,
        temperature: float,
        json_mode: bool,
        stage: str,
    ) -> str:
        """*stage* is the llm_usage bucket this call is billed to. It is required
        because _complete is shared by every LLM step: hard-coding one label here
        used to bill blueprint repairs and batch translations as "blueprint"."""
        if self.call_budget is not None:
            used = llm_usage.snapshot()["calls"]
            if used >= self.call_budget:
                raise LLMCallBudgetExceeded(
                    f"LLM call budget exhausted: {used} calls already made for this job "
                    f"(limit {self.call_budget}, about 10 per planned scene); stopping instead of "
                    "retrying further. Check the attempt_N_error.txt reports for the repeated failure."
                )
        kwargs: dict[str, Any] = {}
        if json_mode and self.settings.llm_response_format == "json_object":
            kwargs["response_format"] = {"type": "json_object"}
        extra_body = self._extra_body()
        if extra_body:
            kwargs["extra_body"] = extra_body
        try:
            response = client.chat.completions.create(
                model=self.settings.openai_model,
                temperature=temperature,
                max_tokens=self.settings.llm_max_tokens,
                messages=messages,
                **kwargs,
            )
        except Exception as exc:
            status = getattr(exc, "status_code", None)
            if status in (401, 403, 404):
                raise LLMConfigurationError(
                    f"The LLM provider refused the request (HTTP {status}: {exc}). Check "
                    "OPENAI_API_KEY, OPENAI_BASE_URL and the model name "
                    f"(OPENAI_MODEL={self.settings.openai_model}); a repair cannot fix this."
                ) from exc
            raise
        llm_usage.record(stage, self.settings.openai_model, response)
        content = response.choices[0].message.content or ""
        finish = response.choices[0].finish_reason
        if not content.strip():
            raise ValueError(
                f"LLM returned empty content (finish_reason={finish}). "
                "This usually means a reasoning model exhausted its budget thinking; "
                "set VIDEO_API_LLM_ENABLE_THINKING=0 or raise VIDEO_API_LLM_MAX_TOKENS."
            )
        if finish == "length":
            # A truncated JSON either fails to parse with a bare JSONDecodeError
            # or, worse, parses a fragment: name the real cause instead.
            raise ValueError(
                f"LLM response truncated at VIDEO_API_LLM_MAX_TOKENS={self.settings.llm_max_tokens} "
                f"(stage={stage}, {len(content)} chars received); raise the limit or shorten the request"
            )
        return content

    def _duration_policy(self, target: int, scene_cap: tuple[int, int] | None = None) -> dict[str, Any]:
        """Concrete, numeric narration budget so the model writes enough spoken
        text to clear the final duration gate (verify_mp4) instead of a vague
        'fill the duration' instruction. Mirrors video_api.timing."""
        min_seconds = timing.minimum_final_duration(target, self.settings.default_min_duration_seconds)
        min_total_words = timing.required_total_words(target, self.settings.default_min_duration_seconds)
        # scene_cap is Manim's single-call ceiling (timing.MANIM_SCENE_CAP) or None.
        min_scenes, max_scenes = (
            timing.manim_scene_range(target) if scene_cap else timing.scene_count_range(target)
        )
        scene_count = (min_scenes + max_scenes) // 2
        words_per_scene = max(40, round(min_total_words / scene_count))
        return {
            "target_seconds": target,
            "minimum_rendered_seconds": min_seconds,
            "speaking_rate_wpm": timing.ESTIMATION_WPM,
            "min_total_narration_words": min_total_words,
            "min_words_per_scene": words_per_scene,
            "scene_count": {"min": min_scenes, "max": max_scenes},
            "scenes": (
                f"Use {min_scenes} to {max_scenes} scenes, about {round(target / scene_count)} seconds "
                "of narration each. Split a long idea into consecutive scenes rather than holding one visual."
                if scene_cap
                else f"Use {min_scenes} to {max_scenes} scenes: a new scene every "
                f"{timing.SCENE_SECONDS_SHORTEST} to {timing.SCENE_SECONDS_LONGEST} seconds of "
                f"narration, none longer than {timing.MAX_SCENE_SECONDS} seconds. Split a long "
                "idea into consecutive scenes rather than holding one visual."
            ),
            "narration": (
                f"The rendered video is rejected below {min_seconds}s. The spoken narration "
                f"alone must total at least {min_total_words} words (counted across every "
                f"scene's 'text'), roughly {words_per_scene}+ words per scene. Write full "
                "explanatory sentences, not short summaries or bullet labels."
            ),
        }

    def generate_blueprint(
        self,
        prompt: str,
        theme: str | None,
        target_duration_seconds: int | None,
        language: str = "en",
        production_context: dict[str, Any] | None = None,
        research_context: dict[str, Any] | None = None,
    ) -> VideoBlueprint:
        effective_target = target_duration_seconds or self.settings.default_target_duration_seconds
        language = normalize_language(language)
        target_language_name = language_name(language)
        if self.settings.fake_llm:
            logger.info("llm.fake_blueprint.start prompt_chars=%d theme=%s", len(prompt), theme)
            return fake_blueprint(prompt, theme, effective_target)

        if not self.settings.openai_api_key:
            raise RuntimeError("OPENAI_API_KEY is required unless VIDEO_API_FAKE_LLM=1")
        try:
            client = self._build_client()
        except ImportError as exc:
            raise RuntimeError("The openai package is required for LLM generation") from exc

        logger.info(
            "llm.request.start model=%s base_url=%s prompt_chars=%d theme=%s thinking=%s",
            self.settings.openai_model,
            self.settings.openai_base_url,
            len(prompt),
            theme,
            self.settings.llm_enable_thinking,
        )
        user_prompt = {
            "prompt": prompt,
            "theme": theme or "general-stem",
            "output_language": language,
            "output_language_name": target_language_name,
            "language_rules": (
                f"The user prompt can be in any language, but write all spoken narration "
                f"(`text`), beat text_hint values, and short on-screen labels in {target_language_name}. "
                "Keep technical JSON keys and scene keys unchanged; keys must still look like Scene1_HookEN."
            ),
            "target_duration_seconds": effective_target,
            "generation_guidelines": _load_generation_guidelines(self.settings),
            "duration_policy": self._duration_policy(effective_target, timing.MANIM_SCENE_CAP),
            "approved_visual_primitives": VISUAL_PRIMITIVES,
            "production_context": production_context or {},
            "research_context": research_context or {},
            "required_schema": {
                "title": "string",
                "theme": "kebab-case string",
                "slug": "lowercase kebab-case string",
                "target_duration_seconds": effective_target,
                "subject_area": "math | physics | cs | biology | chemistry | engineering | general_stem",
                "difficulty": "intro | intermediate | advanced",
                "audience": "string",
                "teaching_goal": "string",
                "learning_objectives": ["1 to 5 concise learning objectives"],
                "style_notes": "string",
                "scenes": [
                    {
                        "key": "Scene1_HookEN",
                        "title": "string",
                        "duration_seconds": "integer planned duration for this scene",
                        "layout": "one approved visual primitive string",
                        "text": f"{target_language_name} narration for this scene",
                        "visual_intent": "concrete visual plan",
                        "source_ids": ["IDs copied from research_context.sources"],
                        "beats": [
                            {
                                "key": "short_identifier",
                                "at": 0.1,
                                "text_hint": "spoken idea around this moment",
                                "label": "short on-screen text (<= 40 chars)",
                                "visual_action": "exact visual action / instruction",
                            }
                        ],
                    }
                ],
            },
        }
        few_shot_request = {
            "prompt": "Explain the derivative in calculus",
            "theme": "math",
            "output_language": "en",
            "output_language_name": "English",
            "target_duration_seconds": 240,
        }
        content = self._complete(
            client,
            [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": json.dumps(few_shot_request, ensure_ascii=True)},
                {"role": "assistant", "content": json.dumps(_few_shot_example(), ensure_ascii=True)},
                {"role": "user", "content": json.dumps(user_prompt, ensure_ascii=True)},
            ],
            temperature=self.settings.llm_temperature,
            json_mode=True,
            stage="blueprint",
        )
        logger.info("llm.request.done model=%s response_chars=%d", self.settings.openai_model, len(content))
        data = _coerce_blueprint_shape(_extract_json_object(content))
        try:
            return VideoBlueprint.model_validate(data)
        except ValidationError as exc:
            logger.warning("llm.blueprint.invalid errors=%s", exc)
            repaired = self.repair_blueprint(prompt, data, str(exc), language)
            return repaired

    # ----------------------------------------------------------- translation
    def _scenes_per_call(self) -> int:
        """Scenes one LLM answer can carry within VIDEO_API_LLM_MAX_TOKENS.

        ~1200 output tokens per scene: a 45 s narration with props and anchors,
        with headroom for scripts that tokenise 2-3x heavier than English."""
        return max(1, self.settings.llm_max_tokens // 1200)

    def _single_pass_fits(self, target: int) -> bool:
        """Whether one call can write every scene a *target*-second video needs."""
        return timing.scene_count_range(target)[0] <= self._scenes_per_call()

    def _translate_in_groups(
        self,
        client: Any,
        master: dict,
        language: str,
        instructions: dict[str, Any],
        merge_scene: Any,
    ) -> tuple[dict, list[str]]:
        """Translate *master* a few scenes per call, the calls in parallel.

        A whole 30-75 scene blueprint in one call overflows the output budget,
        and a truncated answer would fail every secondary language. *merge_scene*
        copies the structure from the master and returns (scene, hard errors,
        soft errors): a hard error (scene or item or beat count changed) is
        retried then fails the translation; a soft one (anchor not verbatim in
        the translated narration) is retried then returned as a degradation.
        Returns the master-shaped translated dict and those degradations.
        """
        target_language_name = language_name(language)
        scenes = list(master.get("scenes") or [])
        size = self._scenes_per_call()
        groups = [scenes[i : i + size] for i in range(0, len(scenes), size)]
        header = {key: master[key] for key in _TRANSLATED_HEADER if key in master}
        attempts = self.settings.blueprint_scene_attempts

        def translate_group(item: tuple[int, list[dict]]) -> tuple[dict, list[dict], list[str]]:
            index, group = item
            request: dict[str, Any] = {
                "task": f"Translate this part of a video blueprint into {target_language_name}.",
                "output_language": language,
                "output_language_name": target_language_name,
                **instructions,
                "blueprint": {**(header if index == 0 else {}), "scenes": group},
            }
            errors: list[str] = []
            for attempt in range(attempts):
                if errors:
                    request["previous_attempt_errors"] = errors
                try:
                    content = self._complete(
                        client,
                        [
                            {"role": "system", "content": _translation_system_prompt(target_language_name)},
                            {"role": "user", "content": json.dumps(request, ensure_ascii=True)},
                        ],
                        temperature=0.2,
                        json_mode=True,
                        stage="translate",
                    )
                    data = _extract_json_object(content)
                except LLMConfigurationError:
                    raise
                except Exception as exc:
                    errors = [f"translation call failed: {exc}"]
                    continue
                translated = data.get("scenes") if isinstance(data, dict) else None
                if not isinstance(translated, list) or len(translated) != len(group):
                    errors = [f"return exactly {len(group)} scenes, in the same order"]
                    continue
                merged: list[dict] = []
                hard: list[str] = []
                soft: list[str] = []
                for original, candidate in zip(group, translated):
                    scene, scene_hard, scene_soft = merge_scene(original, candidate)
                    merged.append(scene)
                    hard += scene_hard
                    soft += scene_soft
                errors = hard + soft
                if not hard and (not soft or attempt == attempts - 1):
                    return data, merged, soft
                logger.warning(
                    "llm.translate.group_invalid language=%s group=%d attempt=%d errors=%s",
                    language, index, attempt, "; ".join(errors)[:300],
                )
            raise ValueError(
                f"translation into {language} of scenes {group[0].get('key')}..{group[-1].get('key')} "
                f"failed after {attempts} attempts: {'; '.join(errors)[:400]}"
            )

        with ThreadPoolExecutor(max_workers=self.settings.llm_parallel) as pool:
            results = list(pool.map(translate_group, enumerate(groups)))
        translated = dict(master)
        if results:
            first = results[0][0]
            for key, value in header.items():
                candidate = first.get(key)
                if candidate and isinstance(candidate, type(value)):
                    translated[key] = candidate
        translated["scenes"] = [scene for _, merged, _ in results for scene in merged]
        logger.info("llm.translate.groups language=%s scenes=%d groups=%d", language, len(scenes), len(groups))
        return translated, [message for *_, soft in results for message in soft]

    def translate_blueprint(self, master: dict, language: str) -> VideoBlueprint:
        """Translate a validated master blueprint into *language*, preserving the
        whole structure (slug, scene keys, layouts, beat ratios, durations) and
        translating only the human-facing text: title, narration, beat
        text_hint/label, visual_intent, audience, teaching_goal, learning
        objectives. Used by secondary jobs in a multi-language batch so every
        video shares identical content, only the spoken language differs."""
        language = normalize_language(language)
        if self.settings.fake_llm:
            # No real translation offline: keep the master content verbatim so
            # the structure round-trips and the rest of the pipeline still runs.
            logger.info("llm.fake_translate.start language=%s", language)
            return VideoBlueprint.model_validate(master)
        if not self.settings.openai_api_key:
            raise RuntimeError("OPENAI_API_KEY is required for translation unless VIDEO_API_FAKE_LLM=1")

        client = self._build_client()
        translatable = [
            "title", "audience", "teaching_goal", "learning_objectives",
            "scenes[].title", "scenes[].text", "scenes[].visual_intent",
            "scenes[].beats[].text_hint", "scenes[].beats[].label",
        ]
        data, _ = self._translate_in_groups(
            client,
            master,
            language,
            {
                "translate_only_these_fields": translatable,
                "keep_unchanged": [
                    "scenes[].key", "scenes[].layout",
                    "scenes[].duration_seconds", "scenes[].beats[].key",
                    "scenes[].beats[].at",
                ],
            },
            _merge_manim_translation,
        )
        logger.info("llm.translate.done language=%s scenes=%d", language, len(data["scenes"]))
        try:
            return VideoBlueprint.model_validate(data)
        except ValidationError as exc:
            # A repair would re-plan different content; the caller retries the translation.
            raise ValueError(f"translation into {language} failed validation: {exc}") from exc

    def translate_remotion_blueprint(self, master: dict, language: str) -> "RemotionBlueprint":
        """Remotion counterpart of translate_blueprint: translate narration, prop
        text values and beat anchors while keeping component names, prop keys,
        durations and structure intact."""
        from video_api.pipeline import remotion_blueprint as rb

        language = normalize_language(language)
        target = int(master.get("target_duration_seconds") or self.settings.default_target_duration_seconds)
        if self.settings.fake_llm:
            logger.info("llm.fake_translate_remotion.start language=%s", language)
            return RemotionBlueprint.model_validate(master)
        if not self.settings.openai_api_key:
            raise RuntimeError("OPENAI_API_KEY is required for translation unless VIDEO_API_FAKE_LLM=1")

        client = self._build_client()
        data, unmatched_anchors = self._translate_in_groups(
            client,
            master,
            language,
            {
                "translate_only_these_fields": [
                    "title", "audience", "teaching_goal", "learning_objectives",
                    "scenes[].title", "scenes[].narration", "scenes[].visual_intent",
                    "scenes[].beats[].anchor",
                    "every human-readable STRING value inside scenes[].props "
                    "(headings, labels, captions, bullet text); keep prop KEYS, "
                    "numbers, booleans, colours, code, commands, ids, figure_id, "
                    "formulas and icon names unchanged",
                ],
                "keep_unchanged": [
                    "scenes[].key", "scenes[].component",
                    "scenes[].duration_seconds", "scenes[].transition",
                    "the number of items in every props list and the number of beats",
                ],
                "anchor_rule": (
                    "Each beat anchor must stay a verbatim short phrase copied from the "
                    "TRANSLATED narration of the same scene, so it can be found in the audio."
                ),
            },
            _merge_remotion_translation,
        )
        data["degradations"] = list(master.get("degradations") or []) + unmatched_anchors
        logger.info("llm.translate_remotion.done language=%s scenes=%d", language, len(data["scenes"]))
        data = rb.normalize_remotion_blueprint(data, target)
        try:
            return RemotionBlueprint.model_validate(data)
        except ValidationError as exc:
            # A repair would re-plan different content; the caller retries the translation.
            raise ValueError(f"translation into {language} failed validation: {exc}") from exc

    def generate_remotion_blueprint(
        self,
        prompt: str,
        theme: str | None,
        target_duration_seconds: int | None,
        language: str = "en",
        production_context: dict[str, Any] | None = None,
        research_context: dict[str, Any] | None = None,
    ) -> "RemotionBlueprint":
        """Generate a Remotion-engine blueprint (component palette + props)."""
        from video_api.pipeline import remotion_blueprint as rb

        effective_target = target_duration_seconds or self.settings.default_target_duration_seconds
        language = normalize_language(language)
        target_language_name = language_name(language)
        if self.settings.fake_llm:
            logger.info("llm.fake_remotion_blueprint.start prompt_chars=%d theme=%s", len(prompt), theme)
            return rb.fake_remotion_blueprint(
                prompt,
                theme,
                effective_target,
                production_context=production_context,
                research_context=research_context,
            )
        if not self.settings.openai_api_key:
            raise RuntimeError("OPENAI_API_KEY is required unless VIDEO_API_FAKE_LLM=1")
        client = self._build_client()
        if self.settings.blueprint_two_pass:
            try:
                return self._generate_remotion_two_pass(
                    client,
                    prompt,
                    theme,
                    effective_target,
                    language,
                    target_language_name,
                    production_context,
                    research_context,
                )
            except LLMConfigurationError:
                raise
            except Exception as exc:
                # A single call holding every scene would be truncated and hide
                # the real error behind "response truncated".
                if not self._single_pass_fits(effective_target):
                    raise
                logger.warning(
                    "llm.remotion.two_pass.failed error=%s — falling back to single-pass", exc
                )
        return self._generate_remotion_single_pass(
            client,
            prompt,
            theme,
            effective_target,
            language,
            target_language_name,
            production_context,
            research_context,
        )

    def _generate_remotion_single_pass(
        self,
        client: Any,
        prompt: str,
        theme: str | None,
        effective_target: int,
        language: str = "en",
        target_language_name: str = "English",
        production_context: dict[str, Any] | None = None,
        research_context: dict[str, Any] | None = None,
    ) -> "RemotionBlueprint":
        from video_api.pipeline import remotion_blueprint as rb

        logger.info(
            "llm.remotion.request.start model=%s base_url=%s prompt_chars=%d theme=%s",
            self.settings.openai_model,
            self.settings.openai_base_url,
            len(prompt),
            theme,
        )
        user_prompt = {
            "prompt": prompt,
            "theme": theme or "general-stem",
            "output_language": language,
            "output_language_name": target_language_name,
            "language_rules": (
                f"Write narration, labels, props text, and beat anchors in {target_language_name}. "
                "Scene keys keep the EN suffix for renderer compatibility."
            ),
            "target_duration_seconds": effective_target,
            "duration_policy": self._duration_policy(effective_target),
            "production_context": production_context or {},
            "research_context": research_context or {},
        }
        content = self._complete(
            client,
            [
                {"role": "system", "content": rb.REMOTION_SYSTEM_PROMPT},
                {"role": "user", "content": json.dumps(user_prompt, ensure_ascii=True)},
            ],
            temperature=self.settings.llm_temperature,
            json_mode=True,
            stage="blueprint",
        )
        logger.info("llm.remotion.request.done model=%s response_chars=%d", self.settings.openai_model, len(content))
        data = rb.normalize_remotion_blueprint(_extract_json_object(content), effective_target)
        try:
            return RemotionBlueprint.model_validate(data)
        except ValidationError as exc:
            logger.warning("llm.remotion_blueprint.invalid errors=%s", exc)
            return self.repair_remotion_blueprint(
                prompt,
                data,
                str(exc),
                language,
                production_context=production_context,
                research_context=research_context,
                target_duration_seconds=effective_target,
            )

    # ------------------------------------------------------------------ 2-pass
    def _generate_remotion_two_pass(
        self,
        client: Any,
        prompt: str,
        theme: str | None,
        effective_target: int,
        language: str = "en",
        target_language_name: str = "English",
        production_context: dict[str, Any] | None = None,
        research_context: dict[str, Any] | None = None,
        repair_error: str | None = None,
    ) -> "RemotionBlueprint":
        """Outline pass (structure + pedagogy), then one focused call per scene.

        Each scene call writes narration + complete props + verbatim beat
        anchors and is STRICTLY validated (no placeholder props, anchors must
        exist in the narration); failures get targeted retries. Only after
        retries does the lenient normalisation fill gaps, recorded as
        degradations in the blueprint.

        With *repair_error* this is the repair of a blueprint that cannot be
        kept: the error goes to the outline and every scene, and an invalid
        result raises instead of starting another repair.
        """
        from video_api.pipeline import remotion_blueprint as rb

        logger.info(
            "llm.remotion.outline.start model=%s prompt_chars=%d theme=%s",
            self.settings.openai_model,
            len(prompt),
            theme,
        )
        outline_user = {
            "prompt": prompt,
            "theme": theme or "general-stem",
            "output_language": language,
            "output_language_name": target_language_name,
            "language_rules": (
                f"Write all human-facing outline text in {target_language_name}. "
                "Scene keys keep the EN suffix for renderer compatibility."
            ),
            "target_duration_seconds": effective_target,
            "duration_policy": self._duration_policy(effective_target),
            "production_context": production_context or {},
            "research_context": research_context or {},
        }
        if repair_error:
            outline_user["previous_version_rejected_because"] = repair_error[:REPAIR_ERROR_CHARS]
        low, high = timing.accepted_scene_count_range(effective_target)
        # The scene count is fixed here: one cheap outline retry beats a
        # whole-blueprint repair once every scene has been written.
        for attempt in range(2):
            content = self._complete(
                client,
                [
                    {"role": "system", "content": rb.REMOTION_OUTLINE_PROMPT},
                    {"role": "user", "content": json.dumps(outline_user, ensure_ascii=True)},
                ],
                temperature=self.settings.llm_temperature,
                json_mode=True,
                stage="blueprint_outline",
            )
            outline = _extract_json_object(content)
            if not isinstance(outline, dict):
                raise ValueError("outline pass did not return a JSON object")
            outline_scenes = [s for s in (outline.get("scenes") or []) if isinstance(s, dict)]
            if low <= len(outline_scenes) <= high:
                break
            logger.warning(
                "llm.remotion.outline.scene_count attempt=%d scenes=%d accepted=%d-%d",
                attempt, len(outline_scenes), low, high,
            )
            outline_user["previous_attempt_error"] = (
                f"the outline had {len(outline_scenes)} scenes, wrong for a {effective_target}s "
                f"video. {outline_user['duration_policy']['scenes']}"
            )
        else:
            # Writing every scene of an outline the schema will refuse costs N
            # calls for nothing.
            raise ValueError(
                f"outline pass returned {len(outline_scenes)} scenes twice; a {effective_target}s "
                f"video needs {low} to {high}"
            )
        for index, sc in enumerate(outline_scenes, start=1):
            sc["key"] = rb._normalise_key(sc.get("key"), index)
            sc["component"] = rb._normalise_component(sc.get("component"))
            sc["duration_seconds"] = max(
                12, min(timing.MAX_SCENE_SECONDS, int(_safe_int(sc.get("duration_seconds"), 22)))
            )
        if rb.enforce_cold_open(outline_scenes):
            logger.info("llm.remotion.outline.cold_open scene1=TitleScene->QuoteScene")
        _rescale_outline_durations(outline_scenes, effective_target)
        logger.info(
            "llm.remotion.outline.done scenes=%d components=%s",
            len(outline_scenes),
            ",".join(sc["component"] for sc in outline_scenes),
        )

        degradations: list[str] = []
        scenes = self._write_remotion_scenes(
            client,
            prompt,
            outline,
            outline_scenes,
            degradations,
            feedback_by_key=(
                {sc["key"]: repair_error[:REPAIR_ERROR_CHARS] for sc in outline_scenes} if repair_error else None
            ),
            language=language,
            target_language_name=target_language_name,
            production_context=production_context,
            research_context=research_context,
            stage="blueprint_scenes_repair" if repair_error else "blueprint_scenes",
        )

        data: dict[str, Any] = {
            key: outline.get(key)
            for key in (
                "title", "theme", "slug", "subject_area", "difficulty",
                "audience", "teaching_goal", "learning_objectives", "style_notes",
                # Without it every two-pass video fell back to the default palette.
                "art_direction",
            )
        }
        data["target_duration_seconds"] = effective_target
        data["scenes"] = scenes
        data["degradations"] = degradations
        data = rb.normalize_remotion_blueprint(data, effective_target)
        try:
            return RemotionBlueprint.model_validate(data)
        except ValidationError as exc:
            logger.warning("llm.remotion.two_pass.invalid errors=%s", exc)
            if repair_error:
                raise
            return self.repair_remotion_blueprint(
                prompt,
                data,
                str(exc),
                language,
                production_context=production_context,
                research_context=research_context,
                target_duration_seconds=effective_target,
            )

    def _write_remotion_scenes(
        self,
        client: Any,
        prompt: str,
        outline: dict,
        outline_scenes: list[dict],
        degradations: list[str],
        only_keys: set[str] | None = None,
        feedback_by_key: dict[str, str] | None = None,
        previous_by_key: dict[str, dict] | None = None,
        language: str = "en",
        target_language_name: str = "English",
        production_context: dict[str, Any] | None = None,
        research_context: dict[str, Any] | None = None,
        stage: str = "blueprint_scenes",
    ) -> list[dict]:
        """Write scenes in parallel (pass 2). With *only_keys*, rewrite just those
        scenes — used by the scene-level visual-review repair, where *feedback_by_key*
        carries the reviewer's findings and *previous_by_key* the failing version."""
        from video_api.pipeline import remotion_blueprint as rb

        compact = [
            {
                "key": sc["key"],
                "title": sc.get("title") or "",
                "component": sc["component"],
                "goal": str(sc.get("goal") or "")[:240],
            }
            for sc in outline_scenes
        ]
        video_meta = {
            "title": outline.get("title") or "",
            "teaching_goal": outline.get("teaching_goal") or "",
            "audience": outline.get("audience") or "",
            "style_notes": outline.get("style_notes") or "",
            "user_prompt": prompt,
            "production_context": production_context or {},
            "research_context": research_context or {},
        }

        def write_scene(item: tuple[int, dict]) -> dict:
            index, sc = item
            duration = int(sc["duration_seconds"])
            min_words = max(25, round(duration * timing.ESTIMATION_WPM / 60))
            context: dict[str, Any] = {
                "video": video_meta,
                "outline": compact,
                "scene": {
                    "key": sc["key"],
                    "title": sc.get("title") or "",
                    "component": sc["component"],
                    "goal": sc.get("goal") or "",
                    "visual_idea": sc.get("visual_idea") or "",
                    "duration_seconds": duration,
                    **({"figure_id": str(sc["figure_id"])} if sc["component"] == "FigureScene" and sc.get("figure_id") else {}),
                },
                "previous_scene": compact[index - 1] if index > 0 else None,
                "next_scene": compact[index + 1] if index + 1 < len(compact) else None,
                "word_budget": {
                    "min_words": min_words,
                    "speaking_rate_wpm": timing.ESTIMATION_WPM,
                },
                "output_language": language,
                "output_language_name": target_language_name,
                "language_rules": (
                    f"Write narration, props text, and beat anchors in {target_language_name}. "
                    "The user prompt may be in another language. Keep JSON field names unchanged."
                ),
            }
            if previous_by_key and sc["key"] in previous_by_key:
                context["previous_version"] = previous_by_key[sc["key"]]
            scene_dict: dict[str, Any] = {}
            errors: list[str] = []
            if feedback_by_key and sc["key"] in feedback_by_key:
                errors = [f"the previous version was rejected: {feedback_by_key[sc['key']]}"]
            for attempt in range(self.settings.blueprint_scene_attempts):
                request = dict(context)
                if errors:
                    request["previous_attempt_errors"] = errors
                try:
                    content = self._complete(
                        client,
                        [
                            {"role": "system", "content": rb.REMOTION_SCENE_PROMPT},
                            {"role": "user", "content": json.dumps(request, ensure_ascii=True)},
                        ],
                        temperature=self.settings.llm_temperature,
                        json_mode=True,
                        stage=stage,
                    )
                    payload = _extract_json_object(content)
                except LLMConfigurationError:
                    raise
                except Exception as exc:
                    errors = [f"scene call failed: {exc}"]
                    logger.warning(
                        "llm.remotion.scene.attempt_failed key=%s attempt=%d error=%s",
                        sc["key"], attempt, exc,
                    )
                    continue
                if not isinstance(payload, dict):
                    errors = ["response was not a JSON object"]
                    continue
                scene_dict = {
                    "key": sc["key"],
                    "title": sc.get("title") or f"Scene {index + 1}",
                    "component": sc["component"],
                    "duration_seconds": duration,
                    "narration": str(
                        payload.get("narration") or payload.get("text") or payload.get("voiceover") or ""
                    ),
                    "props": payload.get("props") if isinstance(payload.get("props"), dict) else {},
                    "beats": payload.get("beats") or [],
                    "visual_intent": str(sc.get("visual_idea") or "")[:600],
                    "source_ids": list(sc.get("source_ids") or [])[:12],
                }
                if sc["component"] == "FigureScene" and sc.get("figure_id"):
                    # The outline chose the figure; the scene call only writes around it.
                    scene_dict["props"].setdefault("figure_id", str(sc["figure_id"]))
                errors = rb.validate_scene_payload(scene_dict)
                words = len(scene_dict["narration"].split())
                if words < round(min_words * 0.7):
                    errors.append(
                        f"narration has {words} words; this {duration}s scene needs at least "
                        f"{min_words} words of spoken text"
                    )
                if not errors:
                    logger.info("llm.remotion.scene.done key=%s attempt=%d words=%d", sc["key"], attempt, words)
                    return scene_dict
                logger.warning(
                    "llm.remotion.scene.invalid key=%s attempt=%d errors=%s",
                    sc["key"], attempt, "; ".join(errors)[:300],
                )
            if scene_dict:
                degradations.append(
                    f"{sc['key']}: failed strict validation after "
                    f"{self.settings.blueprint_scene_attempts} attempts ({'; '.join(errors)[:200]})"
                )
                return scene_dict
            degradations.append(f"{sc['key']}: scene pass produced no usable payload")
            return {
                "key": sc["key"],
                "title": sc.get("title") or f"Scene {index + 1}",
                "component": sc["component"],
                "duration_seconds": duration,
                "narration": str(sc.get("goal") or "") + " " + str(sc.get("visual_idea") or ""),
                "props": {},
                "beats": [],
                "visual_intent": str(sc.get("visual_idea") or "")[:600],
                "source_ids": list(sc.get("source_ids") or [])[:12],
            }

        targets = [
            (index, sc)
            for index, sc in enumerate(outline_scenes)
            if only_keys is None or sc["key"] in only_keys
        ]
        with ThreadPoolExecutor(max_workers=self.settings.llm_parallel) as pool:
            return list(pool.map(write_scene, targets))

    def rewrite_remotion_scenes(
        self,
        blueprint: "RemotionBlueprint",
        feedback_by_key: dict[str, str],
        language: str = "en",
        production_context: dict[str, Any] | None = None,
        research_context: dict[str, Any] | None = None,
        keep_narration: bool = False,
    ) -> "RemotionBlueprint":
        """Rewrite ONLY the scenes in *feedback_by_key* (flagged by the visual
        review or named by a failure), keeping the rest of the blueprint
        untouched. Unchanged scenes keep their narration, so the TTS cache
        reuses their WAVs on the next attempt. With *keep_narration* the
        rewritten scenes keep theirs too: only props and beats change."""
        from video_api.pipeline import remotion_blueprint as rb

        if not feedback_by_key or self.settings.fake_llm:
            return blueprint
        if keep_narration:
            feedback_by_key = {
                key: f"{hint}\nKeep the narration word for word; change only the visual (props, beats)."
                for key, hint in feedback_by_key.items()
            }
        client = self._build_client()
        outline_scenes = [
            {
                "key": scene.key,
                "title": scene.title,
                "component": scene.component,
                "duration_seconds": scene.duration_seconds,
                "goal": scene.visual_intent or scene.title,
                "visual_idea": scene.visual_intent,
                "figure_id": (scene.props or {}).get("figure_id"),
                "source_ids": scene.source_ids,
            }
            for scene in blueprint.scenes
        ]
        outline = {
            "title": blueprint.title,
            "teaching_goal": blueprint.teaching_goal,
            "audience": blueprint.audience,
            "style_notes": blueprint.style_notes,
        }
        previous_by_key = {
            scene.key: {
                "narration": scene.narration,
                "props": scene.props,
                "beats": [beat.model_dump() for beat in scene.beats],
            }
            for scene in blueprint.scenes
            if scene.key in feedback_by_key
        }
        degradations = list(blueprint.degradations)
        rewritten = self._write_remotion_scenes(
            client,
            blueprint.teaching_goal,
            outline,
            outline_scenes,
            degradations,
            only_keys=set(feedback_by_key),
            feedback_by_key=feedback_by_key,
            previous_by_key=previous_by_key,
            language=normalize_language(language),
            target_language_name=language_name(language),
            production_context=production_context,
            research_context=research_context,
            stage="blueprint_scenes_repair",
        )
        rewritten_by_key = {scene["key"]: scene for scene in rewritten}
        scenes: list[dict] = []
        for scene in blueprint.scenes:
            if scene.key in rewritten_by_key:
                scenes.append(rewritten_by_key[scene.key])
                if keep_narration:
                    scenes[-1]["narration"] = scene.narration
            else:
                scenes.append(scene.model_dump())
        data = blueprint.model_dump()
        data["scenes"] = scenes
        data["degradations"] = degradations
        data = rb.normalize_remotion_blueprint(data, blueprint.target_duration_seconds)
        return RemotionBlueprint.model_validate(data)

    def repair_remotion_blueprint(
        self,
        prompt: str,
        previous: Any,
        error_report: str,
        language: str = "en",
        production_context: dict[str, Any] | None = None,
        research_context: dict[str, Any] | None = None,
        target_duration_seconds: int | None = None,
        keep_narration: bool = False,
    ) -> "RemotionBlueprint":
        """*keep_narration*: the failure concerns neither narration nor duration
        (the caller classifies it by failed step), so no narration changes."""
        from video_api.pipeline import remotion_blueprint as rb

        if self.settings.fake_llm:
            target = target_duration_seconds or (
                previous.get("target_duration_seconds") if isinstance(previous, dict) else None
            )
            return rb.fake_remotion_blueprint(prompt, target_duration_seconds=target)
        if not self.settings.openai_api_key:
            raise RuntimeError("OPENAI_API_KEY is required for LLM repair")
        client = self._build_client()
        # The job's requested duration is authoritative. Falling back to the
        # model's own target_duration_seconds (or the global default) shifts the
        # narration/scene-count gates to a video the user never asked for — a
        # 120s job then fails "3-5 minute videos need at least 8 scenes".
        target = int(
            target_duration_seconds
            or (isinstance(previous, dict) and previous.get("target_duration_seconds"))
            or self.settings.default_target_duration_seconds
        )
        logger.info("llm.remotion.repair.start model=%s error_chars=%d", self.settings.openai_model, len(error_report))
        # Never ask for the whole blueprint in one answer: past ~6 scenes it
        # outgrows the token budget. A valid previous blueprint keeps its outline
        # and gets its scenes rewritten per scene: only the scenes the error
        # names, or all of them when it names none — unless *keep_narration*:
        # then it comes back unchanged and the next attempt re-runs the failed
        # step. A component-mix rejection (MotionQualityError) or a blueprint
        # that never validated needs a new outline, then every scene, through
        # the normal two-pass path.
        blueprint: RemotionBlueprint | None = None
        if isinstance(previous, dict) and previous.get("scenes") and "MotionQualityError" not in error_report:
            try:
                blueprint = RemotionBlueprint.model_validate(rb.normalize_remotion_blueprint(previous, target))
            except (ValidationError, ValueError):
                blueprint = None
        if blueprint is not None:
            keys = [scene.key for scene in blueprint.scenes]
            named = set(_SCENE_KEY_RE.findall(error_report)) & set(keys)
            if keep_narration and not named:
                logger.info("llm.remotion.repair.unchanged reason=no_scene_named")
                return blueprint
            hint = error_report[:REPAIR_ERROR_CHARS]
            logger.info("llm.remotion.repair.scenes scope=%s", sorted(named) or "all")
            return self.rewrite_remotion_scenes(
                blueprint,
                {key: hint for key in (named or keys)},
                language,
                production_context=production_context,
                research_context=research_context,
                keep_narration=keep_narration,
            )
        logger.info("llm.remotion.repair.replan")
        return self._generate_remotion_two_pass(
            client,
            prompt,
            previous.get("theme") if isinstance(previous, dict) else None,
            target,
            normalize_language(language),
            language_name(language),
            production_context,
            research_context,
            repair_error=error_report,
        )

    def repair_blueprint(
        self,
        prompt: str,
        previous: Any,
        error_report: str,
        language: str = "en",
        target_duration_seconds: int | None = None,
        keep_narration: bool = False,
    ) -> VideoBlueprint:
        """*keep_narration*: same rule as repair_remotion_blueprint — an error
        naming no scene returns the blueprint unchanged, otherwise every scene
        keeps its narration (`text`) word for word."""
        if keep_narration and isinstance(previous, dict) and previous.get("scenes"):
            try:
                unchanged = VideoBlueprint.model_validate(previous)
            except ValidationError:
                unchanged = None
            if unchanged is not None and not set(_SCENE_KEY_RE.findall(error_report)) & {
                scene.key for scene in unchanged.scenes
            }:
                logger.info("llm.repair.unchanged reason=no_scene_named")
                return unchanged
        if self.settings.fake_llm:
            logger.info("llm.fake_repair.start prompt_chars=%d", len(prompt))
            target = target_duration_seconds or (
                previous.get("target_duration_seconds") if isinstance(previous, dict) else None
            )
            return fake_blueprint(prompt, target_duration_seconds=target)
        if not self.settings.openai_api_key:
            raise RuntimeError("OPENAI_API_KEY is required for LLM repair")
        client = self._build_client()
        # Same rule as repair_remotion_blueprint: the job's requested duration
        # wins over whatever the broken blueprint (or the global default) says.
        target = target_duration_seconds
        if not target and isinstance(previous, dict):
            target = previous.get("target_duration_seconds")
        target = int(target or self.settings.default_target_duration_seconds)
        logger.info(
            "llm.repair.start model=%s base_url=%s error_chars=%d",
            self.settings.openai_model,
            self.settings.openai_base_url,
            len(error_report),
        )
        content = self._complete(
            client,
            [
                {"role": "system", "content": SYSTEM_PROMPT},
                {
                    "role": "user",
                    "content": json.dumps(
                        {
                            "task": "Repair this video blueprint JSON so it validates.",
                            "original_prompt": prompt,
                            "previous": previous,
                            "errors": error_report,
                            "output_language": normalize_language(language),
                            "output_language_name": language_name(language),
                            "language_rules": (
                                f"Keep or rewrite all spoken narration (`text`), beat hints, and labels in "
                                f"{language_name(language)}. Scene keys still end in EN."
                            ),
                            "generation_guidelines": _load_generation_guidelines(self.settings),
                            "approved_visual_primitives": VISUAL_PRIMITIVES,
                            "duration_policy": self._duration_policy(target, timing.MANIM_SCENE_CAP),
                            "repair_rules": (
                                "Return the COMPLETE top-level VideoBlueprint object, not a dictionary keyed by scene names. "
                                "Required top-level fields are title, theme, slug, target_duration_seconds, subject_area, "
                                "difficulty, audience, teaching_goal, learning_objectives, style_notes, and scenes. "
                                "Keep target_duration_seconds, use the scene count in duration_policy, "
                                "include duration_seconds and an approved visual primitive on every scene. "
                                "If the error mentions narration being too short, LENGTHEN the spoken 'text' of "
                                "scenes until the total word count satisfies duration_policy.min_total_narration_words; "
                                "do not just change field names."
                            ),
                        },
                        ensure_ascii=True,
                    ),
                },
            ],
            temperature=0.15,
            json_mode=True,
            stage="blueprint_repair",
        )
        logger.info("llm.repair.done model=%s response_chars=%d", self.settings.openai_model, len(content))
        data = _extract_json_object(content)
        data = _coerce_repaired_blueprint_shape(data, previous, prompt, target)
        repaired = VideoBlueprint.model_validate(_coerce_blueprint_shape(data))
        if keep_narration and isinstance(previous, dict):
            old_text = {s.get("key"): s.get("text") for s in previous.get("scenes") or [] if isinstance(s, dict)}
            for scene in repaired.scenes:
                if isinstance(old_text.get(scene.key), str):
                    scene.text = old_text[scene.key]
        return repaired
