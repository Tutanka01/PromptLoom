"""Remotion-engine blueprint: system prompt, prop normalisation, fake builder.

The Remotion path asks the LLM to compose a *fixed, tested* React component
palette (no code) plus an optional ``Custom`` escape hatch (free TSX written
later by the Remotion scene-coder). This module owns:

- ``REMOTION_SYSTEM_PROMPT`` — the contract handed to the model;
- ``normalize_remotion_blueprint`` — coerces common LLM output variants and
  turns ``PlotScene`` ``expr`` strings into sampled ``points`` (sandboxed), so
  the React side stays a dumb renderer;
- ``fake_remotion_blueprint`` — a deterministic, gate-passing blueprint for
  ``VIDEO_API_FAKE_LLM=1`` and tests.

The actual OpenAI call lives on ``LLMClient`` (pipeline/llm.py), which reuses
its client/_complete plumbing and calls into here.
"""
from __future__ import annotations

import colorsys
import logging
import math
import re
from typing import Any

from video_api import timing
from video_api.schemas import LIGHT_REMOTION_THEMES, REMOTION_PALETTE, REMOTION_THEMES, RemotionBlueprint

logger = logging.getLogger(__name__)


_ALLOWED_COMPONENTS = set(REMOTION_PALETTE) | {"Custom"}

# Mirrors TRANSITIONS in remotion/src/MainComposition.tsx (+ "auto").
_TRANSITIONS = {"auto", "fade", "rise", "slide-left", "scale", "slide-right", "wipe"}

# Mirrors ICON_NAMES in remotion/src/catalog/Icon.tsx (parity covered by a test).
ICON_NAMES = frozenset({
    "activity", "alert", "arrow-right", "atom", "beaker", "binary", "book", "box",
    "braces", "brain", "bug", "cable", "calculator", "chart", "circuit", "clock",
    "cloud", "code", "cog", "compass", "cpu", "database", "disc", "dna", "exchange",
    "file", "filter", "flask", "folder", "function", "gauge", "git", "globe",
    "graduation", "hash", "infinity", "key", "layers", "lightbulb", "lock", "magnet",
    "memory", "microscope", "monitor", "network", "orbit", "package", "pi", "pointer",
    "radio", "refresh", "repeat", "rocket", "ruler", "scale", "search", "server",
    "settings", "shield", "shuffle", "sigma", "smartphone", "sparkles", "storage",
    "table", "target", "telescope", "terminal", "test-tube", "thermometer", "timer",
    "trending", "triangle", "unlock", "usb", "variable", "waves", "wifi", "workflow",
    "wrench", "x", "zap",
})


def _norm_icon(value: Any) -> str | None:
    """Validate an icon name against the allow-list; unknown -> None (dropped)."""
    name = str(value or "").strip().lower()
    if not name:
        return None
    if name in ICON_NAMES:
        return name
    logger.info("remotion_blueprint.icon_dropped name=%s", name)
    return None

# Lower-cased aliases the model often emits for component names.
_COMPONENT_ALIASES = {
    "title": "TitleScene",
    "titlescene": "TitleScene",
    "intro": "TitleScene",
    "bullet": "BulletScene",
    "bullets": "BulletScene",
    "bulletscene": "BulletScene",
    "list": "BulletScene",
    "summary": "BulletScene",
    "recap": "BulletScene",
    "formula": "FormulaScene",
    "formulascene": "FormulaScene",
    "equation": "FormulaScene",
    "math": "FormulaScene",
    "code": "CodeScene",
    "codescene": "CodeScene",
    "plot": "PlotScene",
    "plotscene": "PlotScene",
    "graph": "PlotScene",
    "chart": "PlotScene",
    "diagram": "DiagramScene",
    "diagramscene": "DiagramScene",
    "graph_diagram": "DiagramScene",
    "comparison": "ComparisonScene",
    "comparisonscene": "ComparisonScene",
    "compare": "ComparisonScene",
    "comparison_table": "ComparisonScene",
    "table": "ComparisonScene",
    "vs": "ComparisonScene",
    "layered_system": "LayeredSystemScene",
    "layeredsystemscene": "LayeredSystemScene",
    "layers": "LayeredSystemScene",
    "layer": "LayeredSystemScene",
    "stack": "LayeredSystemScene",
    "system_layers": "LayeredSystemScene",
    "timeline": "TimelineScene",
    "timelinescene": "TimelineScene",
    "steps": "TimelineScene",
    "process": "TimelineScene",
    "sequence": "TimelineScene",
    "terminal": "TerminalScene",
    "terminalscene": "TerminalScene",
    "shell": "TerminalScene",
    "cli": "TerminalScene",
    "console": "TerminalScene",
    "command": "TerminalScene",
    "memory": "MemoryScene",
    "memoryscene": "MemoryScene",
    "memorygrid": "MemoryScene",
    "grid": "MemoryScene",
    "registers": "MemoryScene",
    "pagetable": "MemoryScene",
    "page_table": "MemoryScene",
    "flow": "FlowScene",
    "flowscene": "FlowScene",
    "packet": "FlowScene",
    "dataflow": "FlowScene",
    "data_flow": "FlowScene",
    "pipeline": "FlowScene",
    "barchart": "BarChartScene",
    "barchartscene": "BarChartScene",
    "bar": "BarChartScene",
    "bars": "BarChartScene",
    "quantities": "BarChartScene",
    "benchmark": "BarChartScene",
    "counter": "CounterScene",
    "counterscene": "CounterScene",
    "metric": "CounterScene",
    "number": "CounterScene",
    "stat": "CounterScene",
    "quote": "QuoteScene",
    "quotescene": "QuoteScene",
    "pullquote": "QuoteScene",
    "statement": "QuoteScene",
    "split": "SplitFocusScene",
    "splitfocus": "SplitFocusScene",
    "splitfocusscene": "SplitFocusScene",
    "split_screen": "SplitFocusScene",
    "splitscreen": "SplitFocusScene",
    "sidebyside": "SplitFocusScene",
    "zoom": "ZoomNarrativeScene",
    "zoomnarrative": "ZoomNarrativeScene",
    "zoomnarrativescene": "ZoomNarrativeScene",
    "canvas": "ZoomNarrativeScene",
    "map_zoom": "ZoomNarrativeScene",
    "network": "NetworkMapScene",
    "networkmap": "NetworkMapScene",
    "networkmapscene": "NetworkMapScene",
    "network_map": "NetworkMapScene",
    "graph_map": "NetworkMapScene",
    "image": "ImageScene",
    "imagescene": "ImageScene",
    "photo": "ImageScene",
    "still": "ImageScene",
    "footage": "FootageScene",
    "footagescene": "FootageScene",
    "video": "FootageScene",
    "broll": "FootageScene",
    "b_roll": "FootageScene",
    "figure": "FigureScene",
    "figurescene": "FigureScene",
    "fig": "FigureScene",
    "paper_figure": "FigureScene",
    "document_figure": "FigureScene",
    "custom": "Custom",
    "freeform": "Custom",
    "free": "Custom",
}

_PALETTE_LINE = (
    "- TitleScene:   { title: str, subtitle?: str, accent?: \"#hex\" }  — a section card; NEVER scene 1 (every scene title is already shown large at its start)\n"
    "- BulletScene:  { title: str, bullets: [str, ...(2-5)], icons?: [icon_name|null per bullet], caption?: str, accent?: \"#hex\" }\n"
    "- FormulaScene: { title: str, formulas: [latex_str, ...(1-3)], caption?: str }\n"
    "      latex example: \"f'(x) = \\\\lim_{h \\\\to 0} \\\\frac{f(x+h)-f(x)}{h}\" (escape backslashes for JSON)\n"
    "- CodeScene:    { title: str, code: \"line1\\nline2\", lang: \"python|c|cpp|bash|tsx|javascript|typescript|sql|rust|go|java|json|yaml\" (anything else is shown as plain text), codeTitle?: str, caption?: str }\n"
    "- PlotScene:    { title: str, expr: \"python expr in x, e.g. 0.18*x**2 or sin(x)\",\n"
    "                  xRange: [min,max], yRange?: [min,max] (omit to auto-fit the data), sweep?: bool, area?: bool, xLabel?: str, yLabel?: str, caption?: str }\n"
    "      SEVERAL curves on the same axes (supply & demand, compared functions) — use INSTEAD of expr:\n"
    "                  curves: [ {expr: str, label: str, dash?: bool, color?: \"#hex\"}, ...(2-3) ]  — every curve needs a short label (legend is automatic)\n"
    "                  markers?: [ {x: number, y: number, label?: str} ]  — named points (equilibrium, intersection, optimum); dashed guides to both axes are automatic.\n"
    "                  Axes get real numeric tick labels; give economic/physical axis names via xLabel/yLabel (e.g. \"Quantité\", \"Prix\").\n"
    "- DiagramScene: { title: str,\n"
    "                  nodes: [ {id: str, label: str, x: number(-6..6), y: number(-3..3), color?: \"#hex\", icon?: icon_name} ],\n"
    "                  edges: [ {from: id, to: id, color?: \"#hex\", label?: str} ], caption?: str }\n"
    "- ComparisonScene: { title: str, left: {label: str, items: [str, ...(2-5)]},\n"
    "                  right: {label: str, items: [str, ...(2-5)]}, caption?: str }  — two columns side by side (user vs kernel, before vs after)\n"
    "- LayeredSystemScene: { title: str, layers: [ {label: str, sub?: str, color?: \"#hex\"}, ...(2-5) ], caption?: str }  — stacked bands top->bottom (e.g. App / System Call / Kernel / Hardware)\n"
    "- TimelineScene: { title: str, steps: [ {label: str, sub?: str}, ...(2-5) ], caption?: str }  — left->right sequence / process / lifecycle\n"
    "- TerminalScene: { title: str, command: str, output?: str, caption?: str }  — a shell command typed out + its output\n"
    "- MemoryScene:  { title: str, cells: [ {label?: str, sub?: str, color?: \"#hex\", highlight?: bool}, ...(up to 12) ], cols?: int(1-6), caption?: str }  — grid of cells: memory, page tables, registers, stack frames\n"
    "- FlowScene:    { title: str, stages: [ {label: str, sub?: str, icon?: icon_name}, ...(2-5) ], caption?: str }  — a packet travels left->right through stages (data flow, a syscall's path)\n"
    "- BarChartScene: { title: str, bars: [ {label: str, value: number, color?: \"#hex\"}, ...(2-6) ], unit?: str, caption?: str }  — quantities / benchmarks / comparisons\n"
    "      SEVERAL series per category (models x methods, before/after per case) — use INSTEAD of bars, never\n"
    "      \"Model · method\" bar labels: groups: [str, ...(2-6)], series: [ {label: str, values: [number per group], color?: \"#hex\"}, ...(2-4) ]\n"
    "      (legend automatic). unit: \"%\", \"ms\", \"MiB\"... shown after each value. Beats: one anchor per bar (or per group).\n"
    "- CounterScene: { title: str, value: number, prefix?: str, suffix?: str, label?: str, decimals?: int, caption?: str }  — one big animated metric (throughput, size, count)\n"
    "- QuoteScene:   { quote: str, author?: str, accent?: \"#hex\" }  — a full-screen headline quotation/statement revealed word-by-word (beats: quote; +1 if author)\n"
    "- SplitFocusScene: { title?: str, caption?: str,\n"
    "                  left:  {kind: \"code\"|\"plot\"|\"formula\"|\"bullets\"|\"terminal\", ...kind props},\n"
    "                  right: {kind: \"code\"|\"plot\"|\"formula\"|\"bullets\"|\"terminal\", ...kind props} }  — two live panels side by side (cause/effect, code + its result).\n"
    "                  kind props mirror the matching scene: code{code,lang?,codeTitle?}, plot{expr|points,xRange,yRange,xLabel?,yLabel?}, formula{formulas[1-2]}, bullets{bullets[2-4],heading?}, terminal{command,output?}. Beats: left, right, then inner items.\n"
    "- ZoomNarrativeScene: { canvas: [ {id: str, label: str, x: number(-6..6), y: number(-3..3), sub?: str, detail?: str}, ...(2-8) ],\n"
    "                  path?: [id, ...], accent?: \"#hex\" }  — a camera zooms/pans across a big canvas, focusing each item in `path` order. Beats: one anchor per path stop.\n"
    "- NetworkMapScene: { nodes: [ {id: str, label: str, group?: str}, ...(2-10) ], links: [ {a: id, b: id, label?: str} ] }  — an animated node-link graph for a complex system. Do NOT provide x/y; positions are auto-computed. Beats: one anchor per node.\n"
    "- ImageScene:   { title: str, asset_query: str, caption?: str, motion?: \"ken-burns|pan-left|pan-right|push-in\" } — a sourced still image; NEVER provide a URL\n"
    "- FootageScene: { title: str, asset_query: str, caption?: str, motion?: \"push-in|static\" } — sourced real B-roll; NEVER provide a URL\n"
    "- FigureScene:  { title: str, figure_id: \"fig_NN from research_context.figures\", callouts: [ {label: str(2-6 words), region?: \"rN from that figure's regions\"}, ...(1-5) ], caption?: str }\n"
    "      — a REAL figure from the user's uploaded document, shown whole; each callout is revealed (and, with a region,\n"
    "        zoomed onto) when its beat anchor is spoken. ONLY when research_context.figures exists. Beats: one anchor per callout.\n"
    "- Custom:       { } — use ONLY when no palette component fits; describe the visual fully in `visual_intent`.\n"
    "      A separate expert step writes bespoke React/Remotion code for it. Prefer palette components."
)

# Neutral one-line description of each palette, listed to the LLM in
# alphabetical order. Under art_direction "auto" the model chooses freely: no
# palette is recommended, featured first or presented as the fallback.
_THEME_DESCRIPTIONS = {
    "blueprint": "dark, technical blue",
    "carbon": "dark, high-contrast neutral greys",
    "default": "dark navy, academic, vivid accents; the name is historical, not a recommendation",
    "forest": "dark, natural greens",
    "paper": "light, ink on warm paper",
    "plum": "dark, warm plum tones",
    "synthwave": "dark, retro neon",
}
_ART_DIRECTION_ENUM = " | ".join(sorted(REMOTION_THEMES))
_ART_DIRECTION_RULE = (
    "- ART DIRECTION: if production_context.art_direction names a palette (anything other than \"auto\"),\n"
    "  set \"art_direction\" to exactly that value. Otherwise choose freely the palette that suits this\n"
    "  subject and tone — none is preferred and none is a fallback: "
    + "; ".join(f"{name} ({_THEME_DESCRIPTIONS[name]})" for name in sorted(REMOTION_THEMES))
    + ".\n  It recolours the whole video; pick ONE for the entire blueprint."
)

REMOTION_SYSTEM_PROMPT = f"""You are a STEM explainer-video director. Design a short narrated video as STRICT JSON.
The video is rendered by composing a fixed library of tested React (Remotion) scene components — you
choose a component and its props per scene; you do NOT write code.

Return ONLY one JSON object (no prose, no markdown fences) with this shape:
{{
  "title": "short video title",
  "theme": "kebab-case theme",
  "slug": "kebab-case-slug",
  "target_duration_seconds": <int>,
  "subject_area": "math | physics | cs | biology | chemistry | engineering | general_stem",
  "difficulty": "intro | intermediate | advanced",
  "audience": "who this is for",
  "teaching_goal": "one sentence",
  "learning_objectives": ["1 to 5 concise objectives"],
  "style_notes": "visual style in one or two sentences",
  "art_direction": "{_ART_DIRECTION_ENUM}",
  "scenes": [
    {{ "key": "Scene1_HookEN", "title": "short scene title",
       "narration": "full spoken sentences for this scene (this is the spine)",
       "duration_seconds": <int>, "component": "<ComponentName>",
       "props": {{ ... }},
       "source_ids": ["src_01"],
       "beats": [ {{ "anchor": "3-8 word phrase copied VERBATIM from this scene's narration" }} ],
       "visual_intent": "concrete visual plan (required for Custom)" }}
  ]
}}

Components and their props:
{_PALETTE_LINE}

Rules:
- The narration is the spine; each scene's visual MUST match what is spoken at that moment.
- COLD OPEN: scene 1 is the hook itself — a question, surprising fact, concrete contrast or exact
  real-world image (QuoteScene, ComparisonScene, exact ImageScene/FootageScene, or Custom). Never open
  with a TitleScene: each scene's title is already shown large while its narration starts. End with a
  concise BulletScene recap.
- Scene keys are ordered Scene1_..., Scene2_..., each ending in EN (e.g. Scene3_LimitEN).
- Choose the component that fits the sentence: equations->FormulaScene, a function/data->PlotScene,
  code->CodeScene, relationships/systems->DiagramScene, lists/definitions->BulletScene,
  two things contrasted->ComparisonScene, stacked layers (app/kernel/hardware)->LayeredSystemScene,
  an ordered process/lifecycle->TimelineScene, a shell command + output->TerminalScene,
  memory/page-tables/registers->MemoryScene, data moving through stages->FlowScene,
  quantities/benchmarks->BarChartScene, one headline metric->CounterScene.
- Prefer this richer palette over plain BulletScene whenever a sentence has structure (a contrast,
  layers, ordered steps, or a command) — a varied, topic-specific visual reads far better than lists.
- BEATS: for every scene whose component shows multiple items (bullets, layers, steps, stages, cells,
  nodes, formulas, comparison items), add "beats": one anchor per visual item, in display order.
  Each anchor is the exact 3-8 word phrase from THIS scene's narration spoken at the moment that item
  should appear (copy it verbatim, do not paraphrase). The renderer aligns the voiceover and reveals
  each item exactly when its anchor is spoken. For ComparisonScene, order anchors as all left items
  then all right items. Scenes with a single visual (TitleScene, CounterScene) may omit beats.
  Spread the anchors over the whole narration: at most two sentences follow the last one.
- On-screen labels stay around 7 words and never repeat a narration sentence.
- Use Custom rarely, only when nothing in the palette fits.
- Use ImageScene/FootageScene only when production_context.visuals.allow_stock is true and a real-world
  image adds meaning. Never use generic server-room B-roll while explaining an invisible mechanism.
- CINEMATIC MODE: build a motion-led sequence, not a slide deck. Keep BulletScene for the final recap
  only whenever the material can be visualised structurally. Prefer FlowScene, DiagramScene,
  TimelineScene, PlotScene, MemoryScene, ComparisonScene, or a justified Custom scene. If stock media
  is allowed and the topic has an observable real-world anchor, include 1-2 semantically exact media
  scenes with precise asset_query values. The narration of a media scene must explicitly discuss what
  the image proves or grounds. Do not add decorative media just to satisfy a quota.
- When research_context is present, attach only its valid IDs as scene.source_ids. Never invent IDs.
- When research_context.figures is present, the video explains the user's document: show its 2-4 most
  explanatory figures with FigureScene (existing figure ids only, each figure at most once) and make the
  narration walk through what each figure shows. Never use FigureScene without research_context.figures.
{_ART_DIRECTION_RULE}
Palette hints: user=#3A86FF, gold=#FFBE0B, success=#06D6A0, purple=#9B5DE5, danger=#FB5607."""


# --------------------------------------------------------------------------- #
# Prop normalisation
# --------------------------------------------------------------------------- #
_SAFE_MATH = {
    name: getattr(math, name)
    for name in ("sin", "cos", "tan", "exp", "log", "sqrt", "pi", "e", "pow", "fabs", "atan", "asin", "acos", "sinh", "cosh", "tanh")
}
_SAFE_MATH["abs"] = abs


def _to_float(value: Any, default: float) -> float:
    try:
        result = float(value)
        return result if math.isfinite(result) else default
    except (TypeError, ValueError):
        return default


def _clip(value: Any, limit: int) -> str:
    """Whitespace-collapsed text of at most *limit* characters, cut at a word
    boundary with an ellipsis — never mid-word ("Qwen3-32B · déri"). The
    renderer fits text to its box, so these limits only bound pathological
    lengths; a normal label is kept whole."""
    text = " ".join(str(value if value is not None else "").split())
    if len(text) <= limit:
        return text
    cut = text[: limit - 1]
    space = cut.rfind(" ")
    if space >= limit * 0.5:
        cut = cut[:space]
    return cut.rstrip(" ,;:·—–-") + "…"


_HEX_COLOR_RE = re.compile(r"^#?([0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")
# WCAG 2.x 3:1 contrast for graphics against the darkest theme background.
_MIN_LUMINANCE = 0.115
# ... and against the paper background (#F6F1E7, luminance ~0.88) of the light
# theme: (0.88 + 0.05) / (L + 0.05) >= 3  <=>  L <= 0.26.
_MAX_LUMINANCE_ON_LIGHT = 0.26
# The "Palette hints" hexes the prompts give the model are the default theme's
# tokens. Mapped back to the token, they follow the video's art direction
# (a synthwave or paper video gets its own blue, not the default one).
_THEME_TOKEN_BY_HEX = {
    "3A86FF": "user",
    "FFBE0B": "kernel",
    "06D6A0": "success",
    "9B5DE5": "purple",
    "FB5607": "danger",
}


def _luminance(r: float, g: float, b: float) -> float:
    def channel(c: float) -> float:
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4

    return 0.2126 * channel(r) + 0.7152 * channel(g) + 0.0722 * channel(b)


def _readable_color(value: Any, light: bool = False) -> Any:
    """Keep an LLM hex colour (a node's icon and accent line) readable on the
    video's theme.

    A palette-hint hex becomes the matching theme token (``var(--c-user, ...)``)
    so it follows the art direction. Otherwise, on the dark themes a too-dark
    colour like navy ``#1e3a8a`` is lightened, and on the light ``paper`` theme
    a too-light one like ``#FFD166`` is darkened, keeping the hue, until it
    reaches 3:1 contrast. Other values (theme tokens, CSS names) pass through."""
    if not isinstance(value, str):
        return value
    match = _HEX_COLOR_RE.match(value.strip())
    if not match:
        return value
    digits = match.group(1)
    if len(digits) == 3:
        digits = "".join(c * 2 for c in digits)
    token = _THEME_TOKEN_BY_HEX.get(digits.upper())
    if token:
        return f"var(--c-{token}, #{digits.upper()})"
    r, g, b = (int(digits[i:i + 2], 16) / 255 for i in (0, 2, 4))
    hue, lightness, sat = colorsys.rgb_to_hls(r, g, b)
    if light:
        if _luminance(r, g, b) <= _MAX_LUMINANCE_ON_LIGHT:
            return value
        while lightness > 0.05 and _luminance(r, g, b) > _MAX_LUMINANCE_ON_LIGHT:
            lightness = max(0.05, lightness - 0.02)
            r, g, b = colorsys.hls_to_rgb(hue, lightness, sat)
    else:
        if _luminance(r, g, b) >= _MIN_LUMINANCE:
            return value
        while lightness < 0.92 and _luminance(r, g, b) < _MIN_LUMINANCE:
            lightness = min(0.92, lightness + 0.02)
            r, g, b = colorsys.hls_to_rgb(hue, lightness, sat)
    return "#{:02X}{:02X}{:02X}".format(*(round(c * 255) for c in (r, g, b)))


def _readable_colors(value: Any, light: bool = False) -> Any:
    """Apply :func:`_readable_color` to every ``color``/``accent`` in props."""
    if isinstance(value, dict):
        return {
            key: _readable_color(item, light) if key in {"color", "accent"} else _readable_colors(item, light)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_readable_colors(item, light) for item in value]
    return value


def sample_expr(expr: str, x0: float, x1: float, n: int = 48) -> list[list[float]]:
    """Evaluate a single-variable python expression on a grid (sandboxed math)."""
    points: list[list[float]] = []
    for i in range(n + 1):
        x = x0 + (x1 - x0) * i / n
        try:
            y = float(eval(expr, {"__builtins__": {}}, {**_SAFE_MATH, "x": x}))  # noqa: S307 (sandboxed)
            if not math.isfinite(y):
                y = 0.0
        except Exception:
            y = 0.0
        points.append([round(x, 4), round(y, 4)])
    return points


def _clamp_range(value: Any, lo: float, hi: float, fallback: tuple[float, float]) -> list[float]:
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        return list(fallback)
    a = max(lo, min(hi, _to_float(value[0], fallback[0])))
    b = max(lo, min(hi, _to_float(value[1], fallback[1])))
    if b <= a:
        return list(fallback)
    return [round(a, 3), round(b, 3)]


def _norm_plot_curves(value: Any, x_range: list[float]) -> list[dict[str, Any]]:
    """Multi-curve PlotScene: sample each curve's expr (or pass its points),
    dropping entries with no usable data. At most 3 curves stay readable."""
    if not isinstance(value, list):
        return []
    out: list[dict[str, Any]] = []
    for curve in value[:3]:
        if not isinstance(curve, dict):
            continue
        pts = curve.get("points")
        expr = str(curve.get("expr") or "").strip()
        if (not isinstance(pts, list) or not pts) and expr:
            pts = sample_expr(expr, x_range[0], x_range[1])
        if not isinstance(pts, list) or not pts:
            continue
        entry: dict[str, Any] = {"points": pts}
        if curve.get("label"):
            entry["label"] = _clip(curve["label"], 40)
        if curve.get("dash"):
            entry["dash"] = True
        if curve.get("color"):
            entry["color"] = str(curve["color"])[:24]
        out.append(entry)
    return out


def _norm_plot_markers(value: Any, x_range: list[float]) -> list[dict[str, Any]]:
    """Named points (equilibrium/intersection). x is clamped into xRange; y is
    kept as-is (the component auto-fits its y-range around markers too)."""
    if not isinstance(value, list):
        return []
    out: list[dict[str, Any]] = []
    for marker in value[:4]:
        if not isinstance(marker, dict) or marker.get("x") is None or marker.get("y") is None:
            continue
        x = _to_float(marker.get("x"), x_range[0])
        y = _to_float(marker.get("y"), 0.0)
        entry: dict[str, Any] = {
            "x": round(max(x_range[0], min(x_range[1], x)), 4),
            "y": round(y, 4),
        }
        if marker.get("label"):
            entry["label"] = _clip(marker["label"], 32)
        if marker.get("guides") is False:
            entry["guides"] = False
        out.append(entry)
    return out


def _as_str_list(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, (list, tuple)):
        return [str(item) for item in value if str(item).strip()]
    return []


# On-screen labels: the prompt asks for ~7 words; reject only clear sentences.
# Scripts written without spaces (CJK, Thai) are measured in characters.
_LABEL_MAX_WORDS = 12
_LABEL_MAX_UNSPACED_CHARS = 20
_UNSPACED_SCRIPT_RE = re.compile(r"[฀-๿぀-ヿ㐀-䶿一-鿿豈-﫿]")


def _label_too_long(label: str) -> bool:
    # Operators and numbers are not words: "a = b + c - d" is a short label.
    words = [token for token in label.split() if any(ch.isalpha() for ch in token)]
    return (
        len(words) > _LABEL_MAX_WORDS
        or len(_UNSPACED_SCRIPT_RE.findall(label)) > _LABEL_MAX_UNSPACED_CHARS
    )


def _bullets_from_narration(text: str, count: int = 3) -> list[str]:
    """Last-resort labels when the model gave none: the opening words of each
    sentence, never the whole sentence — the screen must not recite the voice."""
    sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+|(?<=[。！？])", text) if s.strip()]
    bullets: list[str] = []
    for sentence in sentences[:count]:
        full = " ".join(sentence.rstrip(" .,:;!?。！？").split())
        label = full[:10] if _UNSPACED_SCRIPT_RE.search(full) else " ".join(full.split()[:5])
        bullets.append(label + ("…" if len(label) < len(full) else ""))
    return [b for b in bullets if b] or ["Key idea"]


def _norm_beats(value: Any) -> list[dict[str, str]]:
    """Coerce blueprint beats into [{anchor}], tolerating strings and aliases.

    Anchors are matched fuzzily against the aligned audio downstream
    (pipeline/beats.py); an anchor the TTS never speaks simply resolves to a
    null cue, so light coercion here is safe.
    """
    out: list[dict[str, str]] = []
    if isinstance(value, (list, tuple)):
        for item in list(value)[:10]:
            if isinstance(item, str):
                anchor = item
            elif isinstance(item, dict):
                anchor = str(
                    item.get("anchor") or item.get("phrase") or item.get("text") or item.get("when") or ""
                )
            else:
                continue
            anchor = " ".join(anchor.split())[:80]
            if len(anchor) >= 3:
                out.append({"anchor": anchor})
    return out


def _label_items(value: Any, fallback_label: str) -> dict[str, Any]:
    """Coerce a comparison column into {label, items[<=5]}, tolerating LLM variants."""
    if isinstance(value, dict):
        label = _clip(value.get("label") or value.get("title") or fallback_label, 48) or fallback_label
        items = _as_str_list(value.get("items") or value.get("bullets") or value.get("points"))[:5]
    elif isinstance(value, (list, tuple)):
        label, items = fallback_label, _as_str_list(value)[:5]
    else:
        label, items = fallback_label, []
    return {"label": label, "items": items}


def _norm_cells(value: Any) -> list[dict[str, Any]]:
    """Coerce MemoryScene cells into {label?, sub?, color?, highlight?}."""
    out: list[dict[str, Any]] = []
    if isinstance(value, (list, tuple)):
        for item in list(value)[:12]:
            if isinstance(item, dict):
                cell: dict[str, Any] = {}
                if item.get("label") is not None:
                    cell["label"] = _clip(item["label"], 14)
                if item.get("sub"):
                    cell["sub"] = _clip(item["sub"], 18)
                if isinstance(item.get("color"), str):
                    cell["color"] = item["color"]
                if item.get("highlight"):
                    cell["highlight"] = True
                out.append(cell or {"label": ""})
            elif isinstance(item, (str, int, float)):
                out.append({"label": _clip(item, 14)})
    return out


def _norm_bars(value: Any) -> list[dict[str, Any]]:
    """Coerce BarChartScene bars into {label, value, color?}."""
    out: list[dict[str, Any]] = []
    if isinstance(value, (list, tuple)):
        for item in list(value)[:6]:
            if isinstance(item, dict):
                bar: dict[str, Any] = {
                    "label": _clip(item.get("label") or item.get("name") or "?", 40) or "?",
                    "value": _to_float(item.get("value"), 0.0),
                }
                if isinstance(item.get("color"), str):
                    bar["color"] = item["color"]
                out.append(bar)
    return out


def _norm_bar_series(props: dict[str, Any]) -> tuple[list[str], list[dict[str, Any]]] | None:
    """Grouped BarChartScene: groups[2-6] x series[1-4], each series holding one
    value per group. None when the shape is not usable (the scene then falls
    back to plain ``bars``)."""
    groups = [_clip(g, 32) for g in _as_str_list(props.get("groups") or props.get("categories"))][:6]
    raw = props.get("series")
    if len(groups) < 2 or not isinstance(raw, list):
        return None
    series: list[dict[str, Any]] = []
    for item in raw[:4]:
        if not isinstance(item, dict):
            continue
        values = item.get("values") or item.get("data")
        if not isinstance(values, (list, tuple)) or len(values) < len(groups):
            continue
        entry: dict[str, Any] = {
            "label": _clip(item.get("label") or item.get("name") or f"Series {len(series) + 1}", 32),
            "values": [_to_float(v, 0.0) for v in list(values)[: len(groups)]],
        }
        if isinstance(item.get("color"), str):
            entry["color"] = item["color"]
        series.append(entry)
    return (groups, series) if series else None


def _norm_records(value: Any, keys: tuple[str, ...], extra: tuple[str, ...], cap: int = 40) -> list[dict[str, Any]]:
    """Coerce a list of {label, ...} records (for layers/steps); skip empties."""
    out: list[dict[str, Any]] = []
    if isinstance(value, (list, tuple)):
        for item in list(value)[:5]:
            if isinstance(item, dict):
                label = ""
                for k in keys:
                    if item.get(k):
                        label = _clip(item[k], cap)
                        break
                if not label:
                    continue
                record: dict[str, Any] = {"label": label}
                for k in extra:
                    if k == "color":
                        if isinstance(item.get("color"), str):
                            record["color"] = item["color"]
                    elif k == "icon":
                        icon = _norm_icon(item.get("icon"))
                        if icon:
                            record["icon"] = icon
                    elif item.get(k):
                        record[k] = _clip(item[k], 60)
                out.append(record)
            elif isinstance(item, str) and item.strip():
                out.append({"label": _clip(item, cap)})
    return out


_SPLIT_KINDS = ("code", "plot", "formula", "bullets", "terminal")


def _norm_panel(value: Any) -> dict[str, Any] | None:
    """Normalise one SplitFocus panel to a bounded kind, or None if invalid.

    Bounded kinds are fully deterministic (no external asset). ``image``/
    ``footage`` are intentionally excluded in this version (they would require
    the asset resolver to descend into nested props)."""
    if not isinstance(value, dict):
        return None
    kind = str(value.get("kind") or "").strip().lower()
    if kind not in _SPLIT_KINDS:
        return None
    if kind == "code":
        code = str(value.get("code") or "").strip()
        if not code:
            return None
        out: dict[str, Any] = {"kind": "code", "code": code[:1200]}
        if value.get("lang"):
            out["lang"] = str(value["lang"])[:24]
        if value.get("codeTitle"):
            out["codeTitle"] = _clip(value["codeTitle"], 60)
        return out
    if kind == "terminal":
        command = str(value.get("command") or value.get("cmd") or "").strip()
        if not command:
            return None
        out = {"kind": "terminal", "command": command[:200]}
        if value.get("output"):
            out["output"] = str(value["output"])[:400]
        return out
    if kind == "formula":
        formulas = [str(f).strip() for f in (value.get("formulas") or []) if str(f).strip()]
        if not formulas:
            return None
        return {"kind": "formula", "formulas": formulas[:2]}
    if kind == "bullets":
        bullets = [str(b).strip() for b in (value.get("bullets") or []) if str(b).strip()]
        if not bullets:
            return None
        out = {"kind": "bullets", "bullets": bullets[:4]}
        if value.get("heading"):
            out["heading"] = _clip(value["heading"], 60)
        return out
    # plot
    x_range = _clamp_range(value.get("xRange"), -50, 50, (-4.0, 4.0))
    expr = value.get("expr")
    pts = value.get("points")
    if expr:
        pts = sample_expr(str(expr), x_range[0], x_range[1], n=80)
    if not isinstance(pts, list) or not pts:
        return None
    out = {"kind": "plot", "points": pts, "xRange": x_range}
    if value.get("yRange") is not None:
        out["yRange"] = _clamp_range(value.get("yRange"), -200, 200, (-2.0, 6.0))
    if value.get("xLabel"):
        out["xLabel"] = _clip(value["xLabel"], 32)
    if value.get("yLabel"):
        out["yLabel"] = _clip(value["yLabel"], 32)
    return out


def _network_layout(n: int) -> list[tuple[float, float]]:
    """Deterministic golden-angle spiral placement, squashed to 16:9 and scaled
    to the canvas bounds. Same n -> same coordinates (render must be
    deterministic). No randomness, no seed needed."""
    if n <= 0:
        return []
    if n == 1:
        return [(0.0, 0.0)]
    golden = math.pi * (3.0 - math.sqrt(5.0))  # ~2.39996 rad
    radius = min(5.0, 1.6 + n * 0.18)
    out: list[tuple[float, float]] = []
    for i in range(n):
        r = radius * math.sqrt((i + 0.5) / n)
        a = i * golden
        x = round(max(-6.0, min(6.0, r * math.cos(a))), 3)
        y = round(max(-3.0, min(3.0, r * 0.62 * math.sin(a))), 3)
        out.append((x, y))
    return out


def _normalise_props(scene: dict[str, Any], degradations: list[str] | None = None) -> dict[str, Any]:
    component = scene.get("component")
    props = dict(scene.get("props") or {})
    title = scene.get("title") or props.get("title") or ""
    narration = scene.get("narration") or ""
    props.setdefault("title", title)

    def degrade(message: str) -> None:
        # A placeholder keeps the render alive, but it is content the viewer was
        # never meant to see — record it so report.json can expose it.
        full = f"{scene.get('key', '?')}: {message}"
        logger.warning("remotion_blueprint.degraded %s", full)
        if degradations is not None:
            degradations.append(full)

    if component == "PlotScene":
        x_range = _clamp_range(props.get("xRange"), -50, 50, (-4.0, 4.0))
        props["xRange"] = x_range
        # yRange is optional: when absent the Plot component auto-fits the data,
        # which is safer than an LLM guess (a wrong range clips the curve).
        if props.get("yRange") is not None:
            props["yRange"] = _clamp_range(props.get("yRange"), -200, 200, (-2.0, 6.0))
        else:
            props.pop("yRange", None)
        curves = _norm_plot_curves(props.get("curves"), x_range)
        if curves:
            props["curves"] = curves
            props.pop("expr", None)
            props.pop("points", None)
        else:
            props.pop("curves", None)
            if not props.get("points"):
                expr = str(props.pop("expr", "") or "")
                if not expr:
                    degrade("PlotScene without expr/points/curves — generic parabola injected")
                    expr = "0.18*x**2"
                props["points"] = sample_expr(expr, x_range[0], x_range[1])
            else:
                props.pop("expr", None)
        markers = _norm_plot_markers(props.get("markers"), x_range)
        if markers:
            props["markers"] = markers
        else:
            props.pop("markers", None)
    elif component == "BulletScene":
        bullets = _as_str_list(props.get("bullets"))[:5]
        if not bullets:
            degrade("BulletScene without bullets — short labels cut from narration sentences")
            bullets = _bullets_from_narration(narration)
        props["bullets"] = bullets
        if props.get("icons") is not None:
            raw_icons = props["icons"] if isinstance(props["icons"], (list, tuple)) else []
            props["icons"] = [_norm_icon(icon) for icon in list(raw_icons)[: len(bullets)]]
    elif component == "FormulaScene":
        formulas = _as_str_list(props.get("formulas"))[:3]
        if not formulas:
            degrade("FormulaScene without formulas — placeholder 'y = f(x)' injected")
            formulas = ["y = f(x)"]
        props["formulas"] = formulas
    elif component == "CodeScene":
        if not str(props.get("code") or "").strip():
            degrade("CodeScene without code — placeholder comment injected")
            props["code"] = "# code"
        props.setdefault("lang", "python")
    elif component == "DiagramScene":
        nodes = props.get("nodes") if isinstance(props.get("nodes"), list) else []
        if not nodes:
            degrade("DiagramScene without nodes")
        for node in nodes:
            if isinstance(node, dict):
                node["label"] = _clip(node.get("label") or node.get("id") or "", 48)
                node["x"] = max(-6.0, min(6.0, _to_float(node.get("x"), 0.0)))
                node["y"] = max(-3.0, min(3.0, _to_float(node.get("y"), 0.0)))
                icon = _norm_icon(node.get("icon"))
                if icon:
                    node["icon"] = icon
                else:
                    node.pop("icon", None)
        props["nodes"] = nodes
        edges = props.get("edges") if isinstance(props.get("edges"), list) else []
        for edge in edges:
            if isinstance(edge, dict) and edge.get("label"):
                edge["label"] = _clip(edge["label"], 40)
        props["edges"] = edges
    elif component == "ComparisonScene":
        for side, fallback_label in (("left", "A"), ("right", "B")):
            column = _label_items(props.get(side), fallback_label)
            if not column["items"]:
                degrade(f"ComparisonScene {side} column without items — short labels cut from narration")
                column["items"] = _bullets_from_narration(narration, 3)
            props[side] = column
    elif component == "LayeredSystemScene":
        layers = _norm_records(props.get("layers"), ("label", "name", "title"), ("sub", "color"))
        if not layers:
            degrade("LayeredSystemScene without layers — short labels cut from narration")
            layers = [{"label": b} for b in _bullets_from_narration(narration, 4)]
        props["layers"] = layers
    elif component == "TimelineScene":
        steps = _norm_records(props.get("steps"), ("label", "name", "title"), ("sub",), cap=48)
        if not steps:
            degrade("TimelineScene without steps — short labels cut from narration")
            steps = [{"label": b} for b in _bullets_from_narration(narration, 4)]
        props["steps"] = steps
    elif component == "TerminalScene":
        command = str(props.get("command") or props.get("cmd") or "").strip()
        if not command:
            degrade("TerminalScene without command — placeholder 'echo hello' injected")
            command = "echo hello"
        props["command"] = command[:120]
        output = props.get("output")
        if output is not None:
            props["output"] = str(output)[:500]
    elif component == "MemoryScene":
        cells = _norm_cells(props.get("cells"))
        if not cells:
            degrade("MemoryScene without cells — generic 0x0..0x7 grid injected")
            cells = [{"label": f"0x{i:X}"} for i in range(8)]
        props["cells"] = cells
        props["cols"] = max(1, min(6, int(_to_float(props.get("cols"), 4))))
    elif component == "FlowScene":
        stages = _norm_records(props.get("stages"), ("label", "name", "title"), ("sub", "icon"), cap=40)
        if not stages:
            degrade("FlowScene without stages — short labels cut from narration")
            stages = [{"label": b} for b in _bullets_from_narration(narration, 4)]
        props["stages"] = stages
    elif component == "BarChartScene":
        grouped = _norm_bar_series(props)
        props.pop("categories", None)
        if grouped:
            props["groups"], props["series"] = grouped
            props.pop("bars", None)
        else:
            props.pop("groups", None)
            props.pop("series", None)
            bars = _norm_bars(props.get("bars"))
            if not bars:
                degrade("BarChartScene without bars — INVENTED values injected")
                sentences = _bullets_from_narration(narration, 4)
                bars = [
                    {"label": _clip(s.split()[0] if s.split() else "?", 12), "value": float((i + 2) * 2)}
                    for i, s in enumerate(sentences)
                ]
            props["bars"] = bars
        unit = _clip(props.get("unit"), 12) if props.get("unit") is not None else ""
        if unit:
            props["unit"] = unit
        else:
            props.pop("unit", None)
    elif component == "CounterScene":
        if props.get("value") is None:
            degrade("CounterScene without value — placeholder 100 injected")
        props["value"] = _to_float(props.get("value"), 100.0)
        for key in ("prefix", "suffix", "label"):
            if props.get(key) is not None:
                props[key] = _clip(props[key], 40)
        if props.get("decimals") is not None:
            props["decimals"] = max(0, min(3, int(_to_float(props.get("decimals"), 0))))
    elif component == "QuoteScene":
        quote = str(props.get("quote") or "").strip()
        if len(quote) < 3:
            degrade("QuoteScene without a quote — fell back to short labels cut from narration")
            scene["component"] = "BulletScene"
            return {"title": title, "bullets": _bullets_from_narration(narration, 3)}
        out: dict[str, Any] = {"quote": _clip(quote, 240)}
        author = str(props.get("author") or "").strip()
        if author:
            out["author"] = _clip(author, 80)
        if props.get("accent"):
            out["accent"] = str(props["accent"])
        return out
    elif component == "SplitFocusScene":
        left = _norm_panel(props.get("left"))
        right = _norm_panel(props.get("right"))
        if left is None or right is None:
            degrade("SplitFocusScene without two valid bounded panels — fell back to a bullet list")
            scene["component"] = "BulletScene"
            return {"title": title, "bullets": _bullets_from_narration(narration, 4)}
        out = {"left": left, "right": right}
        if props.get("title"):
            out["title"] = _clip(props["title"], 80)
        if props.get("caption"):
            out["caption"] = _clip(props["caption"], 160)
        return out
    elif component == "ZoomNarrativeScene":
        raw_items = props.get("canvas") if isinstance(props.get("canvas"), list) else []
        items: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        for i, it in enumerate(raw_items[:8]):
            if not isinstance(it, dict):
                continue
            iid = str(it.get("id") or f"n{i}").strip()[:24]
            if not iid or iid in seen_ids:
                continue
            seen_ids.add(iid)
            node: dict[str, Any] = {
                "id": iid,
                "label": _clip(it.get("label") or iid, 48),
                "x": max(-6.0, min(6.0, _to_float(it.get("x"), 0.0))),
                "y": max(-3.0, min(3.0, _to_float(it.get("y"), 0.0))),
            }
            if it.get("sub"):
                node["sub"] = _clip(it["sub"], 48)
            if it.get("detail"):
                node["detail"] = _clip(it["detail"], 120)
            items.append(node)
        if len(items) < 2:
            degrade("ZoomNarrativeScene with fewer than 2 canvas items — fell back to a bullet list")
            scene["component"] = "BulletScene"
            return {"title": title, "bullets": _bullets_from_narration(narration, 4)}
        raw_path = props.get("path") if isinstance(props.get("path"), list) else []
        path: list[str] = []
        for pid in raw_path:
            sid = str(pid).strip()
            if sid in seen_ids and sid not in path:
                path.append(sid)
        for node in items:  # append any unvisited node, preserving canvas order
            if node["id"] not in path:
                path.append(node["id"])
        out = {"canvas": items, "path": path}
        if props.get("accent"):
            out["accent"] = str(props["accent"])
        return out
    elif component == "NetworkMapScene":
        raw_nodes = props.get("nodes") if isinstance(props.get("nodes"), list) else []
        nodes: list[dict[str, Any]] = []
        ids: set[str] = set()
        for i, nd in enumerate(raw_nodes[:10]):
            if not isinstance(nd, dict):
                continue
            nid = str(nd.get("id") or f"n{i}").strip()[:24]
            if not nid or nid in ids:
                continue
            ids.add(nid)
            node = {"id": nid, "label": _clip(nd.get("label") or nid, 40)}
            if nd.get("group"):
                node["group"] = str(nd["group"])[:24]
            nodes.append(node)
        if not nodes:
            degrade("NetworkMapScene without nodes — fell back to a bullet list")
            scene["component"] = "BulletScene"
            return {"title": title, "bullets": _bullets_from_narration(narration, 4)}
        coords = _network_layout(len(nodes))
        for node, (x, y) in zip(nodes, coords):
            node["x"], node["y"] = x, y
        raw_links = props.get("links") if isinstance(props.get("links"), list) else []
        links: list[dict[str, Any]] = []
        for lk in raw_links[:20]:
            if not isinstance(lk, dict):
                continue
            a, b = str(lk.get("a") or "").strip(), str(lk.get("b") or "").strip()
            if a in ids and b in ids and a != b:
                link = {"a": a, "b": b}
                if lk.get("label"):
                    link["label"] = _clip(lk["label"], 32)
                links.append(link)
        return {"nodes": nodes, "links": links}
    elif component == "FigureScene":
        figure_id = str(props.get("figure_id") or props.get("figure") or props.get("id") or "").strip()[:16]
        callouts: list[dict[str, Any]] = []
        raw_callouts = props.get("callouts") if isinstance(props.get("callouts"), list) else []
        for item in raw_callouts[:5]:
            if isinstance(item, str):
                item = {"label": item}
            if not isinstance(item, dict):
                continue
            label = _clip(item.get("label") or item.get("text") or "", 60)
            if not label:
                continue
            callout: dict[str, Any] = {"label": label}
            region = str(item.get("region") or "").strip()[:8]
            if region:
                callout["region"] = region
            callouts.append(callout)
        # src, aspect, boxes and credit are set by the worker from the stored
        # figure (assets.py); never trust them from the model.
        out = {"title": title, "figure_id": figure_id, "callouts": callouts}
        if props.get("caption"):
            out["caption"] = _clip(props["caption"], 160)
        return out
    elif component in {"ImageScene", "FootageScene"}:
        query = " ".join(str(props.get("asset_query") or props.get("query") or title).split())[:180]
        if not query:
            degrade(f"{component} without asset_query")
            query = str(title or "educational technology")
        props["asset_query"] = query
        props.pop("query", None)
        # Direct URLs from an LLM are untrusted and have unknown rights. The
        # worker's allow-listed asset provider is the only code allowed to set src.
        props.pop("src", None)
        motion = str(props.get("motion") or ("ken-burns" if component == "ImageScene" else "push-in"))
        allowed = {"ken-burns", "pan-left", "pan-right", "push-in", "static"}
        props["motion"] = motion if motion in allowed else "push-in"
    return props


def apply_art_direction(blueprint: Any, requested: str) -> bool:
    """Impose the appearance requested by the job (``art_direction`` of the
    create request) on a Remotion blueprint, whatever the LLM chose.

    ``"auto"`` keeps the LLM's choice. Otherwise the palette is overwritten and
    every prop colour is re-read for it: normalisation made the LLM's hex
    colours readable on the palette the LLM had picked, which may be dark while
    the imposed one is light (or the reverse). Runs after generation, repair
    and translation alike, so a forced palette can never be lost. Returns True
    when the blueprint was changed."""
    if requested in {"", "auto"} or not hasattr(blueprint, "art_direction"):
        return False
    if requested not in REMOTION_THEMES:
        raise ValueError(f"unknown art_direction {requested!r}")
    light = requested in LIGHT_REMOTION_THEMES
    changed = blueprint.art_direction != requested
    blueprint.art_direction = requested
    for scene in blueprint.scenes:
        props = getattr(scene, "props", None)
        if isinstance(props, dict):
            fixed = _readable_colors(props, light=light)
            if fixed != props:
                scene.props = fixed
                changed = True
    return changed


def enforce_cold_open(outline_scenes: list[dict[str, Any]]) -> bool:
    """Turn an outline that opens on a TitleScene into a cold open.

    Runs on the two-pass OUTLINE, before any narration exists: scene 1 becomes a
    QuoteScene — the hook stated as a one-line headline — and its goal is told
    so, which the per-scene writer then honours. A title card as the first
    scene is dead air (the Shell already shows every scene title large while
    its narration starts). Returns True when the outline was changed."""
    if len(outline_scenes) < 2 or outline_scenes[0].get("component") != "TitleScene":
        return False
    first = outline_scenes[0]
    first["component"] = "QuoteScene"
    goal = str(first.get("goal") or "").strip()
    first["goal"] = (
        "Cold open: state the video's hook as ONE short, striking headline (a question or a surprising "
        "claim) in `quote`, and make the narration pose that question before any definition."
        + (f" {goal}" if goal else "")
    )
    return True


def _normalise_component(value: Any) -> str:
    raw = str(value or "").strip()
    if raw in _ALLOWED_COMPONENTS:
        return raw
    return _COMPONENT_ALIASES.get(raw.lower().replace(" ", "_"), "BulletScene")


def _normalise_key(value: Any, index: int) -> str:
    raw = str(value or "").strip()
    match = re.match(r"^Scene(\d+)_([A-Za-z0-9]+?)(?:EN)?$", raw)
    if match:
        return f"Scene{index}_{match.group(2)}EN"
    cleaned = re.sub(r"[^A-Za-z0-9]+", "", raw) or "Scene"
    return f"Scene{index}_{cleaned}EN"


def normalize_remotion_blueprint(data: Any, target_duration_seconds: int) -> dict[str, Any]:
    """Coerce common LLM output variants into a RemotionBlueprint-shaped dict."""
    if not isinstance(data, dict):
        raise ValueError("Remotion blueprint must be a JSON object")
    coerced = dict(data)
    # The caller's target is authoritative (it comes from the job request). A
    # model echoing a different target_duration_seconds would silently shift the
    # narration/scene-count gates onto a video length the user never asked for.
    coerced["target_duration_seconds"] = target_duration_seconds
    subject = str(coerced.get("subject_area") or coerced.get("theme") or "general_stem").strip().lower().replace("-", "_")
    coerced["subject_area"] = subject if subject in {
        "math", "physics", "cs", "biology", "chemistry", "engineering", "general_stem"
    } else "general_stem"
    difficulty = str(coerced.get("difficulty") or "intro").strip().lower()
    coerced["difficulty"] = difficulty if difficulty in {"intro", "intermediate", "advanced"} else "intro"
    # Clamp the art-direction palette to the known set so a stale/invalid value
    # never fails the whole blueprint; an absent/unknown palette is the default look.
    art_direction = str(coerced.get("art_direction") or coerced.get("palette") or "default").strip().lower()
    coerced["art_direction"] = art_direction if art_direction in set(REMOTION_THEMES) else "default"
    coerced["learning_objectives"] = (
        coerced.get("learning_objectives") or coerced.get("objectives") or ["Explain the core idea clearly."]
    )
    if not coerced.get("slug"):
        base = str(coerced.get("title") or "remotion-video")
        coerced["slug"] = (re.sub(r"[^a-z0-9]+", "-", base.lower()).strip("-") or "remotion-video")[:60]
    coerced.setdefault("theme", "general-stem")

    raw_scenes = coerced.get("scenes")
    if not isinstance(raw_scenes, list) or not raw_scenes:
        raise ValueError("Remotion blueprint produced no scenes")
    degradations: list[str] = list(coerced.get("degradations") or [])
    scenes: list[dict[str, Any]] = []
    for index, raw in enumerate(raw_scenes, start=1):
        if not isinstance(raw, dict):
            continue
        scene = dict(raw)
        scene["key"] = _normalise_key(scene.get("key"), index)
        scene["title"] = scene.get("title") or scene.get("name") or f"Scene {index}"
        scene["narration"] = (
            scene.get("narration")
            or scene.get("text")
            or scene.get("voiceover")
            or scene.get("script")
            or scene.get("spoken_text")
            or ""
        )
        scene["component"] = _normalise_component(scene.get("component"))
        if scene.get("duration_seconds") is not None:
            scene["duration_seconds"] = max(
                8, min(timing.MAX_SCENE_SECONDS, round(_to_float(scene["duration_seconds"], 22.0)))
            )
        scene["visual_intent"] = scene.get("visual_intent") or scene.get("visual") or scene.get("visual_description") or ""
        props = _normalise_props(scene, degradations)
        if isinstance(props.get("caption"), str):
            props["caption"] = _clip(props["caption"], 160)
        scene["props"] = _readable_colors(props, light=coerced["art_direction"] in LIGHT_REMOTION_THEMES)
        scene["beats"] = _norm_beats(scene.get("beats") or scene.get("anchors") or scene.get("cues"))
        raw_source_ids = scene.get("source_ids") or scene.get("sources") or []
        if isinstance(raw_source_ids, str):
            raw_source_ids = [raw_source_ids]
        scene["source_ids"] = [
            str(source_id)[:40]
            for source_id in raw_source_ids
            if isinstance(source_id, (str, int)) and str(source_id).strip()
        ][:12]
        transition = str(scene.get("transition") or "auto").strip().lower()
        scene["transition"] = transition if transition in _TRANSITIONS else "auto"
        scene.pop("name", None)
        scene.pop("text", None)
        scenes.append(scene)
    coerced["scenes"] = scenes
    coerced["degradations"] = degradations
    return coerced


# --------------------------------------------------------------------------- #
# Two-pass generation: outline prompt + per-scene prompt + strict validation
# --------------------------------------------------------------------------- #

REMOTION_OUTLINE_PROMPT = f"""You are a STEM explainer-video director planning a short narrated video.
Design ONLY the pedagogical outline as STRICT JSON — scene narrations and props are written later,
one scene at a time, from your outline.

Return ONLY one JSON object (no prose, no fences):
{{
  "title": "short video title",
  "theme": "kebab-case theme",
  "slug": "kebab-case-slug",
  "subject_area": "math | physics | cs | biology | chemistry | engineering | general_stem",
  "difficulty": "intro | intermediate | advanced",
  "audience": "who this is for",
  "teaching_goal": "one sentence",
  "learning_objectives": ["1 to 5 concise objectives"],
  "style_notes": "visual style in one or two sentences",
  "art_direction": "{_ART_DIRECTION_ENUM}",
  "scenes": [
    {{ "key": "Scene1_HookEN", "title": "short scene title",
       "component": "<ComponentName>", "duration_seconds": <int>,
       "goal": "the ONE idea this scene must make click (one clause, at most 12 words)",
       "visual_idea": "concrete, topic-specific visual plan (one clause, at most 12 words)",
       "figure_id": "fig_NN (FigureScene only)",
       "source_ids": ["src_01"] }}
  ]
}}

Available components (props come later; pick by what the scene shows):
{_PALETTE_LINE}

Rules:
- Plan the explanation from intuition, to mechanism, to transfer or recap. Scene 1 is a COLD OPEN:
  the hook itself, built around a question, surprising fact, exact real-world image, or concrete
  contrast (QuoteScene, ComparisonScene, ImageScene/FootageScene or Custom) — never a TitleScene;
  the last scene is a BulletScene recap of the key takeaways.
- Every scene's title is shown large while its narration begins, so a TitleScene is rarely needed
  (a section card mid-video at most). Scene keys ordered Scene1_...EN, Scene2_...EN.
- AT MOST 2 BulletScene in the whole video (recap included). Every idea with structure gets a
  structural component: contrast->ComparisonScene, layers->LayeredSystemScene, ordered process->
  TimelineScene or FlowScene, function/data->PlotScene, equations->FormulaScene, code->CodeScene,
  command->TerminalScene, memory->MemoryScene, relationships->DiagramScene.
- Each scene teaches exactly ONE idea; goals must build on each other in order.
- If research_context is supplied, add `source_ids` to each outline scene using only IDs present there.
- If research_context.figures is supplied, the video explains that document: plan 2-4 FigureScene scenes
  (one figure each, `figure_id` from the list) on the figures that carry the core idea, placed where the
  explanation reaches them; use the palette to build intuition around them. Omit FigureScene otherwise.
- Respect production_context: use ImageScene/FootageScene only when stock media is allowed and semantically exact.
- When production_context.mode is "cinematic", keep BulletScene for the final recap only whenever a
  structural visual is possible. Use a varied motion-led mix. If stock media is allowed and an
  observable real-world anchor exists, plan 1-2 precise ImageScene/FootageScene scenes whose media is
  discussed by the narration; otherwise prefer bespoke or structural motion, never generic B-roll.
{_ART_DIRECTION_RULE}
- Respect the duration_policy scene count and per-scene durations handed in the user message."""

REMOTION_SCENE_PROMPT = f"""You write ONE scene of a STEM explainer video, as STRICT JSON.
You receive the video outline, this scene's goal, its component, and its neighbours for continuity.

Return ONLY one JSON object (no prose, no fences):
{{
  "narration": "full spoken sentences for this scene",
  "props": {{ ... complete props for the component ... }},
  "beats": [ {{ "anchor": "3-8 word phrase copied VERBATIM from your narration" }} ]
}}

Component prop reference:
{_PALETTE_LINE}

Rules:
- The narration is spoken aloud by a TTS voice: write natural, flowing sentences with a concrete
  example or analogy. Do not reference the screen ("as you can see"); the visual follows the words.
- Open by linking to the previous scene's idea; end with one short clause leaning toward the next.
- Meet the word budget you are given — too few words and the scene is rejected.
- Props must be COMPLETE and topic-specific: real formulas, real code, real labels. Never leave a
  list empty, never write filler like "example" or "value".
- beats: one anchor per visual item, in display order (ComparisonScene: all left items then all
  right items). Copy each anchor verbatim from your narration — the renderer reveals the item when
  those words are spoken. Mention every visual item's content in the narration so anchors exist.
- Spread the items over the WHOLE narration: the last item's anchor must be spoken in the final
  third, otherwise the picture freezes while the voice goes on and the scene is rejected.
- visual term limit: ~7 words per on-screen label (more than 10 is rejected); labels name the idea,
  they never repeat a narration sentence. Put detail in the narration, not the screen.
- ICONS: where the component supports them (BulletScene icons, DiagramScene nodes[].icon,
  FlowScene stages[].icon), pick a fitting name from this list (anything else is dropped):
  {", ".join(sorted(ICON_NAMES))}
- For ImageScene/FootageScene provide a precise `asset_query`, never `src` or a URL. The worker resolves
  and licenses the media before rendering.
- For FigureScene keep the given `figure_id`. Read that figure's caption/description/regions in
  research_context.figures; write 2-4 callouts naming the parts the narration explains, in the order it
  explains them, each with the matching `region` id when regions exist. The narration describes what the
  viewer is looking at ("on the left, the encoder stack...") and why it matters; one beat anchor per callout.

Example output (component=FlowScene, goal="trace the path of one read() call"):
{{
  "narration": "Let's follow a single read call from start to finish. Your program calls read, and the C library wraps that request into a system call. The CPU then switches into kernel mode, where the kernel checks that your program is allowed to touch that file. Only then does the driver pull the data off the disk and hand it back up the same path.",
  "props": {{
    "title": "The journey of read()",
    "stages": [
      {{ "label": "Program", "sub": "read()" }},
      {{ "label": "libc", "sub": "wraps the call" }},
      {{ "label": "Kernel", "sub": "checks permissions" }},
      {{ "label": "Driver", "sub": "reads the disk" }}
    ]
  }},
  "beats": [
    {{ "anchor": "Your program calls read" }},
    {{ "anchor": "the C library wraps that request" }},
    {{ "anchor": "the kernel checks that your program" }},
    {{ "anchor": "the driver pull the data" }}
  ]
}}"""

# Per-component required props for STRICT validation (pass 2). A scene that
# fails these gets a targeted retry with the error list; only after retries are
# exhausted does the lenient normalisation fill placeholders (recorded as
# degradations).
_LIST_PROPS = {
    "BulletScene": "bullets",
    "FormulaScene": "formulas",
    "LayeredSystemScene": "layers",
    "TimelineScene": "steps",
    "FlowScene": "stages",
    "DiagramScene": "nodes",
    "BarChartScene": "bars",
    "MemoryScene": "cells",
}


# Narration (estimated at timing.ESTIMATION_WPM) allowed after the last reveal.
LAST_ANCHOR_MAX_FROZEN_SECONDS = 12.5

# Formulas are LaTeX, not labels: their length says nothing about recitation.
_LABEL_LISTS = {
    **{component: key for component, key in _LIST_PROPS.items() if component != "FormulaScene"},
    "NetworkMapScene": "nodes",
    "ZoomNarrativeScene": "canvas",
    "FigureScene": "callouts",
}


def _screen_labels(component: str, props: dict[str, Any]) -> list[str]:
    """Short texts a component draws as item labels (not titles or captions)."""
    if component == "ComparisonScene":
        items: list[Any] = []
        for side in ("left", "right"):
            value = props.get(side)
            value = value.get("items") if isinstance(value, dict) else value
            items += list(value) if isinstance(value, (list, tuple)) else []
    else:
        items = props.get(_LABEL_LISTS.get(component, ""))
        if not isinstance(items, (list, tuple)):
            return []
    return [str(item.get("label") or "") if isinstance(item, dict) else str(item) for item in items]


def _items_count(component: str, props: dict[str, Any]) -> int | None:
    """Number of cue-able visual items the component will display, or None."""
    if component == "BarChartScene" and props.get("series"):
        groups = props.get("groups")
        return len(groups) if isinstance(groups, (list, tuple)) else 0
    if component in _LIST_PROPS:
        value = props.get(_LIST_PROPS[component])
        return len(value) if isinstance(value, (list, tuple)) else 0
    if component == "ComparisonScene":
        total = 0
        for side in ("left", "right"):
            value = props.get(side)
            if isinstance(value, dict) and isinstance(value.get("items"), (list, tuple)):
                total += len(value["items"][:5])
            elif isinstance(value, (list, tuple)):
                total += len(value[:5])
        return total
    if component == "FigureScene":
        value = props.get("callouts")
        return len(value) if isinstance(value, (list, tuple)) else 0
    if component in {"ImageScene", "FootageScene"}:
        return None
    return None


def validate_scene_payload(scene: dict[str, Any]) -> list[str]:
    """Strict per-scene checks for pass-2 output. Returns human-readable errors.

    Catches what the lenient normalisation would otherwise paper over with
    placeholders: missing/empty props, anchors that do not appear in the
    narration, and item/anchor count drift on multi-item components.
    """
    from video_api.pipeline.beats import anchor_position

    errors: list[str] = []
    component = str(scene.get("component") or "")
    props = scene.get("props") if isinstance(scene.get("props"), dict) else {}
    narration = str(scene.get("narration") or "")

    if len(narration.split()) < 15:
        errors.append("narration is too short — write full spoken sentences")
    if component in {"ImageScene", "FootageScene"} and not str(props.get("asset_query") or "").strip():
        errors.append(f"{component} requires a concrete props.asset_query")
    if component == "FigureScene":
        if not str(props.get("figure_id") or "").strip():
            errors.append("FigureScene requires props.figure_id from research_context.figures")
        callouts = props.get("callouts")
        if not isinstance(callouts, (list, tuple)) or not [c for c in callouts if c]:
            errors.append("FigureScene needs 1-5 props.callouts naming the parts of the figure the narration explains")

    # Density: more items than the component can show kills comprehension (and
    # the renderer would silently slice them off anyway).
    item_count = _items_count(component, props)
    max_items = 12 if component == "MemoryScene" else 6
    if item_count is not None and item_count > max_items:
        errors.append(
            f"{item_count} visual items is too dense for {component} (max {max_items}) — "
            "keep the strongest items and move the rest into the narration"
        )

    if component == "BarChartScene" and props.get("series"):
        if _norm_bar_series(props) is None:
            errors.append(
                "grouped BarChartScene needs groups (2-6 strings) and series "
                "[{label, values: one number per group}]"
            )
    elif component in _LIST_PROPS:
        key = _LIST_PROPS[component]
        value = props.get(key)
        if not isinstance(value, (list, tuple)) or len([v for v in value if v]) < 2:
            errors.append(f"props.{key} must list at least 2 real items for {component}")
    elif component == "CodeScene":
        code = str(props.get("code") or "").strip()
        if len(code.splitlines()) < 2 or code in {"# code", "..."}:
            errors.append("props.code must contain real, topic-specific code (2+ lines)")
    elif component == "TerminalScene":
        command = str(props.get("command") or props.get("cmd") or "").strip()
        if not command or command == "echo hello":
            errors.append("props.command must be a real, topic-specific shell command")
    elif component == "PlotScene":
        curves = props.get("curves")
        if isinstance(curves, (list, tuple)) and curves:
            for i, curve in enumerate(curves):
                if not isinstance(curve, dict) or (not curve.get("expr") and not curve.get("points")):
                    errors.append(f"props.curves[{i}] needs expr (python expression in x) or points")
                elif not str(curve.get("label") or "").strip():
                    errors.append(f"props.curves[{i}] needs a short label (shown in the legend)")
        elif not props.get("expr") and not props.get("points"):
            errors.append("PlotScene needs props.expr (python expression in x), props.points or props.curves")
    elif component == "ComparisonScene":
        for side in ("left", "right"):
            value = props.get(side)
            items = value.get("items") if isinstance(value, dict) else value
            if not isinstance(items, (list, tuple)) or len(items) < 2:
                errors.append(f"props.{side}.items must list at least 2 real items")
    elif component == "CounterScene":
        if props.get("value") is None:
            errors.append("CounterScene needs a real props.value")
    elif component == "QuoteScene":
        if len(str(props.get("quote") or "").strip()) < 3:
            errors.append("QuoteScene needs props.quote, the statement shown on screen")
    elif component == "SplitFocusScene":
        if _norm_panel(props.get("left")) is None or _norm_panel(props.get("right")) is None:
            errors.append(
                "SplitFocusScene needs props.left and props.right, each a complete panel "
                "{kind: code|plot|formula|bullets|terminal, ...kind props}"
            )
    elif component in {"ZoomNarrativeScene", "NetworkMapScene"}:
        key = "canvas" if component == "ZoomNarrativeScene" else "nodes"
        value = props.get(key)
        if not isinstance(value, (list, tuple)) or len([v for v in value if isinstance(v, dict)]) < 2:
            errors.append(f"props.{key} must list at least 2 real items for {component}")

    # Fallback labels used to recite the narration; a model-written sentence
    # on screen is the same defect.
    for label in _screen_labels(component, props):
        if _label_too_long(label):
            errors.append(
                f"on-screen label {label[:80]!r} is a sentence — keep each label to about 7 words "
                "and let the narration carry the detail"
            )

    beats = scene.get("beats") or []
    anchors = [
        str(b.get("anchor") if isinstance(b, dict) else b) for b in beats if b
    ]
    positions: list[tuple[float, str]] = []
    for anchor in anchors:
        position = anchor_position(narration, anchor) if anchor else None
        if position is None:
            errors.append(
                f"beat anchor {anchor!r} does not appear in the narration — copy it verbatim"
            )
        else:
            positions.append((position, anchor))
    # All items revealed early left the picture frozen for the rest of the scene.
    if len(anchors) >= 2 and positions:
        last, last_anchor = max(positions)
        words_after = (1 - last) * timing.word_count(narration) - timing.word_count(last_anchor)
        frozen = words_after / timing.ESTIMATION_WPM * 60
        if frozen > LAST_ANCHOR_MAX_FROZEN_SECONDS:
            errors.append(
                f"the last visual item is revealed about {frozen:.0f}s before the narration ends, then "
                "the picture stops changing — spread the anchors over the whole scene so the last "
                f"item's anchor leaves at most {LAST_ANCHOR_MAX_FROZEN_SECONDS:.0f}s of narration after it"
            )
    expected = _items_count(component, props)
    if expected is not None and expected >= 2 and anchors:
        if abs(len(anchors) - expected) > 1:
            errors.append(
                f"{len(anchors)} beat anchors for {expected} visual items — provide one anchor "
                "per item in display order"
            )
    elif expected is not None and expected >= 2 and not anchors:
        errors.append(
            "multi-item scene without beats — add one verbatim narration anchor per visual item"
        )
    return errors


# --------------------------------------------------------------------------- #
# Deterministic fake blueprint (FAKE_LLM / tests / docker smoke)
# --------------------------------------------------------------------------- #
def _component_for_layout(layout: str, is_first: bool, is_last: bool) -> str:
    if is_first:
        return "TitleScene"
    if is_last:
        return "BulletScene"
    return {
        "graph_plot": "PlotScene",
        "equation_transform": "FormulaScene",
        "spatial_model": "DiagramScene",
        "process_flow": "DiagramScene",
    }.get(layout, "BulletScene")


def _props_for(component: str, title: str, narration: str, beats: list[Any]) -> dict[str, Any]:
    labels = [getattr(b, "label", "") or getattr(b, "text_hint", "") for b in beats]
    labels = [lbl[:60] for lbl in labels if lbl][:4] or _bullets_from_narration(narration)
    if component == "TitleScene":
        return {"title": title, "subtitle": "A visual, step-by-step explanation", "accent": "#9B5DE5"}
    if component == "PlotScene":
        return {
            "title": title,
            "points": sample_expr("0.18*x**2", -4.0, 4.0),
            "xRange": [-4, 4],
            "yRange": [-1, 5],
            "sweep": True,
            "xLabel": "x",
            "yLabel": "y",
            "caption": "How the quantity changes",
        }
    if component == "FormulaScene":
        return {
            "title": title,
            "formulas": ["f'(x) = \\lim_{h \\to 0} \\frac{f(x+h)-f(x)}{h}"],
            "caption": "The limit definition",
        }
    if component == "DiagramScene":
        return {
            "title": title,
            "nodes": [
                {"id": "a", "label": "Input", "x": -3.2, "y": 0, "color": "#3A86FF"},
                {"id": "b", "label": "Process", "x": 0, "y": 0, "color": "#9B5DE5"},
                {"id": "c", "label": "Output", "x": 3.2, "y": 0, "color": "#06D6A0"},
            ],
            "edges": [
                {"from": "a", "to": "b", "label": ""},
                {"from": "b", "to": "c", "label": ""},
            ],
            "caption": "How the pieces connect",
        }
    if component == "FlowScene":
        return {
            "title": title,
            "stages": [
                {"label": label, "sub": f"Step {index + 1}"}
                for index, label in enumerate(labels[:4])
            ],
            "caption": "The active idea moves with the explanation",
        }
    if component == "TimelineScene":
        return {
            "title": title,
            "steps": [
                {"label": label, "sub": f"Phase {index + 1}"}
                for index, label in enumerate(labels[:4])
            ],
            "caption": "A narration-synchronised sequence",
        }
    if component == "BarChartScene":
        return {
            "title": title,
            "bars": [
                {"label": label[:24], "value": (index + 1) * 24}
                for index, label in enumerate(labels[:4])
            ],
            "caption": "A deterministic animated comparison",
        }
    if component == "LayeredSystemScene":
        return {
            "title": title,
            "layers": [
                {"label": label, "sub": f"Layer {index + 1}"}
                for index, label in enumerate(labels[:4])
            ],
            "caption": "The system is assembled layer by layer",
        }
    if component == "MemoryScene":
        return {
            "title": title,
            "cells": [
                {"label": f"0x{index * 16:02X}", "sub": label[:28], "highlight": index == 1}
                for index, label in enumerate(labels[:4])
            ],
            "cols": 4,
            "caption": "State changes remain visible and concrete",
        }
    return {"title": title, "bullets": labels, "caption": ""}


def fake_remotion_blueprint(
    prompt: str,
    theme: str | None = None,
    target_duration_seconds: int | None = None,
    production_context: dict[str, Any] | None = None,
    research_context: dict[str, Any] | None = None,
) -> RemotionBlueprint:
    """Build a deterministic, gate-passing Remotion blueprint.

    Reuses the curated academic narration from the Manim ``fake_blueprint`` (so
    the narration always clears the shared duration gate) and assigns each scene
    a palette component based on its layout. When the context lists document
    figures, the second scene shows the first one, so the FigureScene path is
    exercised end to end.
    """
    from types import SimpleNamespace

    from video_api.pipeline.llm import fake_blueprint_fields  # deferred: avoid import cycle

    target = int(target_duration_seconds or 240)
    base = SimpleNamespace(
        **fake_blueprint_fields(prompt, theme, target, timing.accepted_scene_count_range(target)[0])
    )
    scenes: list[dict[str, Any]] = []
    last_index = len(base.scenes) - 1
    mode = str((production_context or {}).get("mode") or "technical")
    motion_first_components = [
        "TitleScene",
        "FlowScene",
        "DiagramScene",
        "PlotScene",
        "TimelineScene",
        "BarChartScene",
        "LayeredSystemScene",
        "MemoryScene",
    ]
    for index, scene in enumerate(base.scenes):
        component = (
            motion_first_components[index % len(motion_first_components)]
            if mode in {"editorial", "cinematic"}
            else _component_for_layout(scene.layout, index == 0, index == last_index)
        )
        # Verbatim leading words of each sentence double as beat anchors so the
        # fake path exercises the full align -> cues plumbing end to end.
        sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+", scene.text) if s.strip()]
        beats = [
            {"anchor": " ".join(sentence.split()[:6])}
            for sentence in sentences[:4]
            if len(sentence.split()) >= 3
        ]
        scenes.append(
            {
                "key": scene.key,
                "title": scene.title,
                "narration": scene.text,
                "duration_seconds": scene.duration_seconds,
                "component": component,
                "props": _props_for(component, scene.title, scene.text, scene.beats),
                "beats": beats,
                "visual_intent": scene.visual_intent,
            }
        )
    figures = (research_context or {}).get("figures") or []
    if figures and len(scenes) > 2:
        figure = figures[0]
        target = scenes[1]
        regions = figure.get("regions") or []
        labels = [anchor["anchor"] for anchor in target["beats"]][:3] or ["The figure"]
        target["component"] = "FigureScene"
        target["props"] = {
            "title": target["title"],
            "figure_id": figure["id"],
            "callouts": [
                {"label": " ".join(label.split()[:4]), **({"region": regions[i]["id"]} if i < len(regions) else {})}
                for i, label in enumerate(labels)
            ],
        }
        target["beats"] = [{"anchor": label} for label in labels]
    return RemotionBlueprint(
        title=base.title,
        theme=base.theme,
        slug=base.slug,
        target_duration_seconds=base.target_duration_seconds,
        subject_area=base.subject_area,
        difficulty=base.difficulty,
        audience=base.audience,
        teaching_goal=base.teaching_goal,
        learning_objectives=base.learning_objectives,
        style_notes=base.style_notes,
        scenes=scenes,
    )
