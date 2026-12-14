"""Effective deployment capabilities for GET /v1/capabilities.

The create request accepts many knobs whose real behaviour depends on the
server's environment (.env): the TTS engine limits which languages can be
spoken, research and stock media need a configured provider, the "high"
quality profile only adds something when a vision model exists, and the
render engine has a deployment default. This module derives all of that from
one Settings snapshot so clients (Studio in particular) can build their UI
from the actual platform state instead of hardcoding assumptions.

No secrets leave this module: provider *names* are exposed, keys never.
"""
from __future__ import annotations

import shlex

from video_api.config import Settings
from video_api.languages import SUPPORTED_LANGUAGES
from video_api.schemas import (
    ART_DIRECTION_AUTO,
    DURATION_MAX_SECONDS,
    LIGHT_REMOTION_THEMES,
    REMOTION_THEME_SWATCHES,
    REMOTION_THEMES,
    DURATION_MIN_SECONDS,
    MAX_BATCH_LANGUAGES,
    PROMPT_MAX_CHARS,
    RESEARCH_SOURCES_DEFAULT,
    RESEARCH_SOURCES_MAX,
    RESEARCH_SOURCES_MIN,
    THEME_MAX_CHARS,
    VISUAL_ASSETS_DEFAULT,
    VISUAL_ASSETS_MAX,
    VISUAL_ASSETS_MIN,
)
from video_api.voices import (
    KOKORO_VOICES,
    QUALITY_PROFILES,
    engine_family_for_profile,
    voices_for_family,
)

RENDER_ENGINES = ("manim", "remotion")

# Languages each TTS family can actually speak. None = every language the API
# accepts (SUPPORTED_LANGUAGES). Kokoro derives from its curated catalog so the
# two can never drift apart; Chatterbox ships an English-only model.
_KOKORO_LANGUAGES = tuple(
    sorted({code for voice in KOKORO_VOICES for code in (voice.languages or ())})
)
# Qwen3-TTS-12Hz-1.7B-Base, per its model card and the pinned config.json:
# zh en ja ko de fr ru pt es it (ja/ko are outside SUPPORTED_LANGUAGES). No ar.
_QWEN3_LANGUAGES = ("zh", "en", "ja", "ko", "de", "fr", "ru", "pt", "es", "it")
_FAMILY_LANGUAGES: dict[str, tuple[str, ...] | None] = {
    "chatterbox": ("en",),
    "kokoro": _KOKORO_LANGUAGES,
    "qwen3": _QWEN3_LANGUAGES,
}


def languages_for_family(family: str) -> list[str]:
    """Language codes the family can speak, in SUPPORTED_LANGUAGES order."""
    allowed = _FAMILY_LANGUAGES.get(family)
    if allowed is None:
        return list(SUPPORTED_LANGUAGES)
    return [code for code in SUPPORTED_LANGUAGES if code in allowed]


def _runs_project_chatterbox(command: str) -> bool:
    """True when VIDEO_API_VOICE_COMMAND passes `--engine chatterbox` (or
    chatterbox-turbo) to generate_voice_en.py: the English-only models."""
    try:
        args = shlex.split(command)
    except ValueError:
        return False
    engines = [value for flag, value in zip(args, args[1:]) if flag == "--engine"]
    engines += [arg.split("=", 1)[1] for arg in args if arg.startswith("--engine=")]
    return any(engine in {"chatterbox", "chatterbox-turbo"} for engine in engines)


def languages_for_profile(settings: Settings, profile: str | None) -> list[str]:
    """Languages the engine that speaks this profile covers. The chatterbox /
    local / command engines run VIDEO_API_VOICE_COMMAND: only the project's
    Chatterbox is known to be English-only; any other command is the
    operator's, with unknown languages, so nothing is refused."""
    family = engine_family_for_profile(settings, profile)
    if family == "chatterbox" and not _runs_project_chatterbox(settings.voice_command):
        return list(SUPPORTED_LANGUAGES)
    return languages_for_family(family)


def unsupported_languages_error(
    settings: Settings, profile: str | None, languages: list[str]
) -> str | None:
    """None if the engine that will speak this profile covers every language,
    else the HTTP 422 message, naming an engine that does speak them."""
    family = engine_family_for_profile(settings, profile)
    allowed = languages_for_profile(settings, profile)
    missing = [code for code in languages if code not in allowed]
    if not missing:
        return None
    hint = (
        "le profil 'draft' impose Kokoro: utilisez le profil 'standard'"
        if (profile or "").strip().lower() == "draft"
        else "MOSS-TTS les parle toutes: VIDEO_API_VOICE_ENGINE=moss-remote (serveur vocal "
        "en TTS_SERVER_ENGINE=moss) ou moss"
    )
    return (
        f"le moteur vocal '{family}' ne parle pas: {', '.join(missing)} "
        f"(langues: {', '.join(allowed)}); {hint}"
    )


def _provider_feature(provider: str) -> dict:
    normalized = (provider or "").strip().lower()
    available = normalized not in {"", "none"}
    return {"available": available, "provider": normalized if available else None}


def capabilities_payload(settings: Settings) -> dict:
    engine_by_profile = {
        profile: engine_family_for_profile(settings, profile) for profile in QUALITY_PROFILES
    }
    languages_by_profile = {
        profile: languages_for_profile(settings, profile) for profile in QUALITY_PROFILES
    }
    voice_selection_by_profile = {
        profile: len(voices_for_family(settings, family)) > 0
        for profile, family in engine_by_profile.items()
    }
    return {
        "engine": engine_by_profile["standard"],
        "engine_by_profile": engine_by_profile,
        "languages": [
            {"code": code, "name": name} for code, name in SUPPORTED_LANGUAGES.items()
        ],
        "languages_by_profile": languages_by_profile,
        "voice_selection_by_profile": voice_selection_by_profile,
        "render_engines": list(RENDER_ENGINES),
        # Appearances a request may impose (art_direction); "auto" is the
        # default and lets the LLM choose. Alphabetical: no palette is featured.
        "art_directions": [
            {
                "id": theme,
                "light": theme in LIGHT_REMOTION_THEMES,
                "swatch": REMOTION_THEME_SWATCHES[theme],
            }
            for theme in sorted(REMOTION_THEMES)
        ],
        "features": {
            "research": _provider_feature(settings.research_provider),
            "stock_assets": _provider_feature(settings.asset_provider),
            "visual_review": {
                "available": bool(settings.visual_review_model.strip()),
                "provider": None,
            },
        },
        "limits": {
            "prompt_max_chars": PROMPT_MAX_CHARS,
            "theme_max_chars": THEME_MAX_CHARS,
            "max_batch_languages": MAX_BATCH_LANGUAGES,
            "target_duration_seconds": {
                "min": DURATION_MIN_SECONDS,
                "max": DURATION_MAX_SECONDS,
                # The env default is a free integer; keep the advertised default
                # inside the accepted request window.
                "default": min(
                    max(settings.default_target_duration_seconds, DURATION_MIN_SECONDS),
                    DURATION_MAX_SECONDS,
                ),
            },
            "research_max_sources": {
                "min": RESEARCH_SOURCES_MIN,
                "max": RESEARCH_SOURCES_MAX,
                "default": RESEARCH_SOURCES_DEFAULT,
            },
            "visuals_max_assets": {
                "min": VISUAL_ASSETS_MIN,
                "max": VISUAL_ASSETS_MAX,
                "default": VISUAL_ASSETS_DEFAULT,
            },
        },
        "defaults": {
            "production_mode": settings.production_mode,
            "caption_mode": settings.caption_mode,
            "quality_profile": "standard",
            "render_engine": settings.render_engine,
            "art_direction": ART_DIRECTION_AUTO,
        },
    }
