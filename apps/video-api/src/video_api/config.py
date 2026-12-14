from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

from video_api import timing


logger = logging.getLogger(__name__)


def _render_jobs_env() -> str:
    """Validate VIDEO_API_MANIM_RENDER_JOBS once, at settings load. A typo must
    degrade to "auto" here rather than raise deep inside the pipeline, where the
    ValueError would escape into the repair loop."""
    raw = os.getenv("VIDEO_API_MANIM_RENDER_JOBS", "auto").strip()
    if not raw or raw.lower() == "auto":
        return "auto"
    try:
        parsed = int(raw)
    except ValueError:
        logger.warning(
            "config.manim_render_jobs.invalid value=%r reason=not_an_integer falling_back=auto", raw
        )
        return "auto"
    if parsed < 0:
        logger.warning(
            "config.manim_render_jobs.invalid value=%r reason=negative falling_back=auto", raw
        )
        return "auto"
    return "auto" if parsed == 0 else str(parsed)


def _int_env(name: str, default: int, *, minimum: int = 1) -> int:
    """Validate an integer setting once, at settings load. Same rationale as
    ``_render_jobs_env``: a typo must degrade to the documented default with a
    warning instead of raising while a job is already running."""
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        parsed = int(raw.strip())
    except ValueError:
        logger.warning(
            "config.int.invalid name=%s value=%r reason=not_an_integer falling_back=%d",
            name,
            raw,
            default,
        )
        return default
    if parsed < minimum:
        logger.warning(
            "config.int.invalid name=%s value=%r reason=below_minimum=%d falling_back=%d",
            name,
            raw,
            minimum,
            default,
        )
        return default
    return parsed


def _bool_env(name: str, default: bool = False) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _default_repo_root() -> Path:
    # src/video_api/config.py -> src -> video-api -> apps -> repo
    return Path(__file__).resolve().parents[4]


def _env_path() -> Path:
    override = os.getenv("VIDEO_API_ENV_FILE")
    if override:
        return Path(override)
    repo_root = _default_repo_root()
    root_env = repo_root / ".env"
    legacy_env = repo_root / "apps" / "video-api" / ".env"
    return root_env if root_env.exists() or not legacy_env.exists() else legacy_env


def _unquote_env_value(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
        return value[1:-1]
    if " #" in value:
        value = value.split(" #", 1)[0].rstrip()
    return value


def _load_dotenv_if_present() -> None:
    """Load the root .env (or legacy app .env) without overriding process env."""
    path = _env_path()
    if not path.exists():
        return
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if not key or key.startswith("#") or key in os.environ:
            continue
        os.environ[key] = _unquote_env_value(value)


_load_dotenv_if_present()


@dataclass(frozen=True)
class Settings:
    app_name: str = "PromptLoom API"
    log_level: str = field(default_factory=lambda: os.getenv("VIDEO_API_LOG_LEVEL", "INFO"))
    database_url: str = field(
        default_factory=lambda: os.getenv(
            "VIDEO_API_DATABASE_URL",
            "postgresql+psycopg://video:video@postgres:5432/video_api",
        )
    )
    redis_url: str = field(default_factory=lambda: os.getenv("VIDEO_API_REDIS_URL", "redis://redis:6379/0"))
    jobs_root: Path = field(
        default_factory=lambda: Path(os.getenv("VIDEO_API_JOBS_ROOT", "apps/video-api/data/jobs"))
    )
    repo_root: Path = field(default_factory=lambda: Path(os.getenv("VIDEO_API_REPO_ROOT", str(_default_repo_root()))))
    max_repair_attempts: int = field(
        default_factory=lambda: int(os.getenv("VIDEO_API_MAX_REPAIR_ATTEMPTS", "2"))
    )
    fake_llm: bool = field(default_factory=lambda: _bool_env("VIDEO_API_FAKE_LLM", False))
    # Rendering engine. "manim" (default) keeps the existing Python/Manim path.
    # "remotion" switches materialize + render to the React/Remotion engine
    # (data-driven component palette), reusing the same TTS, assemble and verify
    # steps. This is the only switch needed to change engines.
    render_engine: str = field(default_factory=lambda: os.getenv("VIDEO_API_RENDER_ENGINE", "manim").strip().lower())
    # Render speed knobs (no-GPU VM: Chrome composites on the CPU, so concurrency +
    # frame count are the real levers; the x264 encode is not the bottleneck).
    # - render_fps: Remotion output frame rate. 30 (default) halves the frames to
    #   encode vs 60 for explainer content; raise to 60 for maximum smoothness.
    # - remotion_concurrency: passed to `remotion render --concurrency`. Accepts an int
    #   or a percentage ("75%" ~= 12 tabs on 16 cores). Each Chrome tab uses ~0.5-1 GB,
    #   so on 16 GB cap near ~10-12; lower to "50%" if the worker OOMs.
    # - render_x264_preset: x264 preset for the final encode. "faster" trades a little
    #   file size for a big speed win at crf 18 with near-invisible quality loss.
    render_fps: int = field(default_factory=lambda: _int_env("VIDEO_API_RENDER_FPS", 30))
    remotion_concurrency: str = field(
        default_factory=lambda: os.getenv("VIDEO_API_REMOTION_CONCURRENCY", "75%")
    )
    render_x264_preset: str = field(
        default_factory=lambda: os.getenv("VIDEO_API_RENDER_X264_PRESET", "faster")
    )
    # Manim engine: scenes rendered in parallel, one process each. "auto" =
    # half the CPUs available to the worker, capped at 6 (~0.5 GB RAM per process).
    manim_render_jobs: str = field(default_factory=_render_jobs_env)
    # Manim engine: frame rate of the final render, passed as --fps on top of the
    # -qh preset. 60 (default) is the preset's own rate, so the Manim output is
    # unchanged; lower it to 30 to halve the encode time at the cost of smoothness
    # (Remotion's default). Draft renders keep the -ql preset (15 fps).
    manim_render_fps: int = field(default_factory=lambda: _int_env("VIDEO_API_MANIM_RENDER_FPS", 60))
    # Manim engine: render each scene as soon as its WAV is ready, while the
    # rest of the voice is still being generated. Off by default: the window is
    # narrow (it only opens when the voice outlives the scene coding) and the
    # gain is unmeasured on a real job — opt in to measure it.
    voice_render_overlap: bool = field(
        default_factory=lambda: _bool_env("VIDEO_API_VOICE_RENDER_OVERLAP", False)
    )
    # Both engines: start the voice right after materialization, while the
    # scene coder works (the voice only reads segments_en.json). 0 = voice
    # after scene coding and static validation.
    voice_codegen_overlap: bool = field(
        default_factory=lambda: _bool_env("VIDEO_API_VOICE_CODEGEN_OVERLAP", True)
    )
    # Job-resolved editorial controls. Environment values are defaults; the
    # worker replaces them from VideoJob.production_config before selecting an
    # engine. They are ordinary fields so every downstream component sees one
    # immutable Settings snapshot for the current job.
    production_mode: str = field(default_factory=lambda: os.getenv("VIDEO_API_PRODUCTION_MODE", "technical"))
    caption_mode: str = field(default_factory=lambda: os.getenv("VIDEO_API_CAPTION_MODE", "off"))
    transition_profile: str = field(
        default_factory=lambda: os.getenv("VIDEO_API_TRANSITION_PROFILE", "minimal")
    )
    delivery_promise: str = field(
        default_factory=lambda: os.getenv("VIDEO_API_DELIVERY_PROMISE", "technical_explainer")
    )
    # Research providers are server-side only: callers choose whether research
    # is required, never supply credentials or arbitrary endpoints.
    research_provider: str = field(
        default_factory=lambda: os.getenv("VIDEO_API_RESEARCH_PROVIDER", "none").strip().lower()
    )
    research_api_key: str = field(
        default_factory=lambda: os.getenv("VIDEO_API_RESEARCH_API_KEY", "")
    )
    research_timeout_seconds: float = field(
        default_factory=lambda: float(os.getenv("VIDEO_API_RESEARCH_TIMEOUT_SECONDS", "45"))
    )
    # Licensed stock-media acquisition. Pexels is the first implementation;
    # the interface is intentionally provider-shaped for future adapters.
    asset_provider: str = field(
        default_factory=lambda: os.getenv("VIDEO_API_ASSET_PROVIDER", "none").strip().lower()
    )
    pexels_api_key: str = field(default_factory=lambda: os.getenv("VIDEO_API_PEXELS_API_KEY", ""))
    asset_max_download_mb: int = field(
        default_factory=lambda: int(os.getenv("VIDEO_API_ASSET_MAX_DOWNLOAD_MB", "80"))
    )
    # User-uploaded source documents (PDF). Extracted by the API at upload time
    # and read by the worker, so both must share this directory (a volume in
    # Compose). Retention follows job_ttl_days, counted from the last use.
    documents_root: Path = field(
        default_factory=lambda: Path(os.getenv("VIDEO_API_DOCUMENTS_ROOT", "apps/video-api/data/documents"))
    )
    document_max_mb: int = field(default_factory=lambda: int(os.getenv("VIDEO_API_DOCUMENT_MAX_MB", "40")))
    document_max_pages: int = field(default_factory=lambda: int(os.getenv("VIDEO_API_DOCUMENT_MAX_PAGES", "60")))
    # Characters of document text handed to the blueprint LLM (the sections are
    # budgeted to fit; ~4 characters per token).
    document_prompt_chars: int = field(
        default_factory=lambda: int(os.getenv("VIDEO_API_DOCUMENT_PROMPT_CHARS", "24000"))
    )
    # When a vision model is configured (VIDEO_API_VISION_MODEL), describe each
    # document figure and locate its parts once, so FigureScene callouts can
    # zoom onto the region the narration talks about. Cached per document.
    document_figure_analysis: bool = field(
        default_factory=lambda: _bool_env("VIDEO_API_DOCUMENT_FIGURE_ANALYSIS", True)
    )
    # Word-level forced alignment of the TTS audio (Remotion engine only). Drives
    # narration-synced visual cues (props.cues): each item reveals when its words
    # are actually spoken instead of on an even grid. torchaudio MMS_FA; CPU is
    # fine for short English segments, "auto" picks CUDA when available. Failures
    # are non-fatal (scenes keep their default timings).
    align_enabled: bool = field(default_factory=lambda: _bool_env("VIDEO_API_ALIGN_ENABLED", True))
    align_device: str = field(default_factory=lambda: os.getenv("VIDEO_API_ALIGN_DEVICE", "auto"))
    # Voice mastering applied by assemble_en.sh to the concatenated voiceover at
    # mux time (high-pass, de-esser, gentle compression — see the script for the
    # exact chain). Runs before loudnorm so the measure pass sees the mastered
    # voice. Per-segment WAV caches are untouched. The soundtrack is voice-only
    # by design: no music, no SFX.
    voice_mastering_enabled: bool = field(
        default_factory=lambda: _bool_env("VIDEO_API_VOICE_MASTERING_ENABLED", True)
    )
    # Loudness normalisation (EBU R128) applied by assemble_en.sh so every video
    # ships at the same perceived loudness regardless of the TTS engine's raw
    # level. Target is integrated loudness in LUFS (-14 = YouTube/streaming norm),
    # true_peak the ceiling in dBTP. Disable with VIDEO_API_AUDIO_LOUDNORM_ENABLED=0.
    audio_loudnorm_enabled: bool = field(
        default_factory=lambda: _bool_env("VIDEO_API_AUDIO_LOUDNORM_ENABLED", True)
    )
    audio_loudness_target_lufs: float = field(
        default_factory=lambda: float(os.getenv("VIDEO_API_AUDIO_LOUDNESS_TARGET", "-14"))
    )
    audio_true_peak_db: float = field(
        default_factory=lambda: float(os.getenv("VIDEO_API_AUDIO_TRUE_PEAK", "-1.5"))
    )
    # Post-render audio QC in verify_mp4: measures integrated loudness + true peak
    # of the final file. The conditions it flags are unambiguous defects — a true
    # peak > 0 dBTP is clipping, an integrated level < -45 LUFS is near-silence —
    # and loudnorm normally guarantees compliance, so shipping despite them is
    # never right outside draft iteration. Fatal by default; the draft profile
    # relaxes it and VIDEO_API_AUDIO_QC_FATAL=0 opts out.
    audio_qc_fatal: bool = field(default_factory=lambda: _bool_env("VIDEO_API_AUDIO_QC_FATAL", True))
    default_target_duration_seconds: int = field(
        default_factory=lambda: int(
            os.getenv("VIDEO_API_DEFAULT_TARGET_DURATION_SECONDS", str(timing.DEFAULT_TARGET_DURATION_SECONDS))
        )
    )
    default_min_duration_seconds: int = field(
        default_factory=lambda: int(
            os.getenv("VIDEO_API_DEFAULT_MIN_DURATION_SECONDS", str(timing.DEFAULT_MIN_DURATION_SECONDS))
        )
    )
    # Freeze gate (final render). Held formulas in math videos read as "frozen", so the
    # gate uses two signals: cumulative frozen time (tolerant — a video may legitimately
    # hold visuals) and the single longest frozen stretch (strict — catches a dead scene).
    # The video fails if EITHER the total exceeds max(floor, duration*ratio) or any single
    # stretch exceeds the single-freeze cap.
    verify_max_freeze_ratio: float = field(
        default_factory=lambda: float(os.getenv("VIDEO_API_MAX_FREEZE_RATIO", "0.5"))
    )
    verify_freeze_floor_seconds: float = field(
        default_factory=lambda: float(os.getenv("VIDEO_API_FREEZE_FLOOR_SECONDS", "30"))
    )
    verify_max_single_freeze_seconds: float = field(
        default_factory=lambda: float(os.getenv("VIDEO_API_MAX_FREEZE_SINGLE_SECONDS", "12"))
    )
    # Freeze fatality — fatal by default on BOTH engines. The thresholds above stay
    # tolerant of legitimately held Manim formulas (cumulative frozen time must
    # exceed max(30s, 50% of duration), OR one single stretch must exceed 12s — both
    # generous), so a trip is a genuinely dead scene rather than a held visual, on
    # either engine. The draft profile relaxes the gate for fast iteration and
    # VIDEO_API_FREEZE_FATAL=0 opts out.
    verify_freeze_fatal: bool = field(
        default_factory=lambda: _bool_env("VIDEO_API_FREEZE_FATAL", True)
    )

    openai_base_url: str | None = field(default_factory=lambda: os.getenv("OPENAI_BASE_URL"))
    openai_api_key: str | None = field(default_factory=lambda: os.getenv("OPENAI_API_KEY"))
    openai_model: str = field(default_factory=lambda: os.getenv("OPENAI_MODEL", "gpt-4.1"))
    llm_temperature: float = field(default_factory=lambda: float(os.getenv("VIDEO_API_LLM_TEMPERATURE", "0.35")))
    llm_timeout_seconds: float = field(
        default_factory=lambda: float(os.getenv("VIDEO_API_LLM_TIMEOUT_SECONDS", "180"))
    )
    llm_response_format: str = field(
        default_factory=lambda: os.getenv("VIDEO_API_LLM_RESPONSE_FORMAT", "json_object")
    )
    llm_max_tokens: int = field(default_factory=lambda: int(os.getenv("VIDEO_API_LLM_MAX_TOKENS", "8000")))
    # Reasoning ("thinking") models (e.g. Qwen3) burn the whole token/time budget on
    # hidden reasoning and return empty/truncated JSON. Keep this OFF for structured
    # blueprint generation unless the endpoint genuinely needs it.
    llm_enable_thinking: bool = field(default_factory=lambda: _bool_env("VIDEO_API_LLM_ENABLE_THINKING", False))
    # The OpenAI SDK retries timeouts twice by default, turning one slow call into a
    # 3x hang. Keep retries low so a stuck request fails fast and surfaces clearly.
    llm_max_retries: int = field(default_factory=lambda: int(os.getenv("VIDEO_API_LLM_MAX_RETRIES", "1")))
    # Concurrent LLM calls for per-scene work (scene coders, per-scene blueprint
    # passes). Scenes are independent and the calls are I/O-bound, so a small pool
    # cuts wall time by ~N. Keep modest: a local vLLM/llama.cpp endpoint saturates
    # quickly and slows every request when over-subscribed.
    llm_parallel: int = field(default_factory=lambda: max(1, int(os.getenv("VIDEO_API_LLM_PARALLEL", "3"))))
    # Two-pass Remotion blueprint generation: pass 1 plans a compact outline
    # (structure, components, pedagogy), pass 2 writes each scene in parallel
    # (narration + props + beat anchors) with strict per-scene validation and
    # targeted retries. The model focuses on ~60 words and one component at a
    # time instead of a whole 8-12 scene video, which is where narration and
    # prop quality is won. Set =0 to fall back to the legacy single-pass call.
    blueprint_two_pass: bool = field(default_factory=lambda: _bool_env("VIDEO_API_BLUEPRINT_TWO_PASS", True))
    # Targeted retries when one scene of pass 2 fails validation (placeholder
    # props, anchors not found in the narration, item/beat count mismatch).
    blueprint_scene_attempts: int = field(
        default_factory=lambda: max(1, int(os.getenv("VIDEO_API_BLUEPRINT_SCENE_ATTEMPTS", "2")))
    )

    # v2 default: the LLM authors real, free-form Manim per scene (scene_coder) so videos
    # are visually varied and can use LaTeX, plotted axes and code blocks instead of one
    # fixed card grammar. The deterministic template stays as a per-scene fallback when a
    # generated scene fails validation or compilation. Set =0 to force deterministic-only.
    scene_coder_enabled: bool = field(default_factory=lambda: _bool_env("VIDEO_API_SCENE_CODER_ENABLED", True))
    scene_coder_model: str = field(default_factory=lambda: os.getenv("VIDEO_API_SCENE_CODER_MODEL", ""))
    scene_coder_attempts: int = field(
        default_factory=lambda: int(os.getenv("VIDEO_API_SCENE_CODER_ATTEMPTS", "3"))
    )
    scene_coder_max_tokens: int = field(
        default_factory=lambda: int(os.getenv("VIDEO_API_SCENE_CODER_MAX_TOKENS", "4096"))
    )
    # Prove each generated scene actually renders (undefined-name check + single-scene
    # smoke render) before trusting it, so a runtime error in one scene triggers repair /
    # fallback instead of killing the whole job at the global render. Set =0 to disable.
    scene_coder_smoke_render: bool = field(
        default_factory=lambda: _bool_env("VIDEO_API_SCENE_CODER_SMOKE_RENDER", True)
    )
    scene_coder_smoke_timeout_seconds: int = field(
        default_factory=lambda: int(os.getenv("VIDEO_API_SCENE_CODER_SMOKE_TIMEOUT", "150"))
    )

    # Visual review auto-enables when a vision model is configured: setting
    # VIDEO_API_VISION_MODEL is an unambiguous "I want review", so requiring a
    # second flag just left the gate silently off. VIDEO_API_VISION_ENABLED
    # still overrides in both directions.
    visual_review_enabled: bool = field(
        default_factory=lambda: _bool_env(
            "VIDEO_API_VISION_ENABLED", bool(os.getenv("VIDEO_API_VISION_MODEL", "").strip())
        )
    )
    visual_review_model: str = field(default_factory=lambda: os.getenv("VIDEO_API_VISION_MODEL", ""))
    visual_review_min_score: float = field(
        default_factory=lambda: float(os.getenv("VIDEO_API_VISION_MIN_SCORE", "75"))
    )
    visual_review_max_tokens: int = field(
        default_factory=lambda: int(os.getenv("VIDEO_API_VISION_MAX_TOKENS", "1500"))
    )

    # Default: Qwen3-TTS on the speech server (apps/tts-server, the `tts`
    # service of the root compose stack). The draft profile still forces Kokoro.
    voice_engine: str = field(default_factory=lambda: os.getenv("VIDEO_API_VOICE_ENGINE", "qwen3-remote"))
    # Language for the local TTS (currently only consumed by the kokoro engine, which
    # maps en->lang_code "a", fr->lang_code "f"). Chatterbox ignores it (English model).
    voice_language: str = field(default_factory=lambda: os.getenv("VIDEO_API_VOICE_LANGUAGE", "en"))
    # Kokoro voice id (e.g. "af_bella" for EN, "ff_siwis" for FR). Used when
    # VIDEO_API_VOICE_ENGINE=kokoro. Kokoro is ~5x real-time on CPU vs Chatterbox.
    kokoro_voice: str = field(default_factory=lambda: os.getenv("VIDEO_API_KOKORO_VOICE", "af_bella"))
    voice_command: str = field(
        default_factory=lambda: os.getenv(
            "VIDEO_API_VOICE_COMMAND",
            "uv run --python 3.11 --with chatterbox-tts python generate_voice_en.py "
            "--engine chatterbox --exaggeration 0.45 --cfg-weight 0.55 "
            "--temperature 0.55 --tail-padding 0.9",
        )
    )
    # Silence appended after each scene's narration (seconds). It is part of the
    # scene's duration, so the visual holds its complete state while the voice
    # breathes before the next idea; 0.45 left scenes running into each other.
    voice_tail_padding: float = field(default_factory=lambda: float(os.getenv("VIDEO_API_VOICE_TAIL_PADDING", "0.9")))
    # Voice bank for the MOSS engines: a directory of reference WAVs (plus an
    # optional <id>.json sidecar) exposed as selectable voices by GET /v1/voices.
    # Must be readable by both the API (listing) and the worker (synthesis) —
    # compose mounts apps/video-api/voice-bank there on both services.
    voice_bank_dir: str = field(default_factory=lambda: os.getenv("VIDEO_API_VOICE_BANK_DIR", "/data/voices"))
    # Comma-separated voice ids advertised for the openai engine. Empty = the
    # classic /audio/speech voices (alloy, echo, ...); set it when the
    # OpenAI-compatible server exposes different names.
    openai_tts_voices: str = field(default_factory=lambda: os.getenv("VIDEO_API_OPENAI_TTS_VOICES", ""))
    moss_tts_model: str = field(
        default_factory=lambda: os.getenv("VIDEO_API_MOSS_TTS_MODEL", "OpenMOSS-Team/MOSS-TTS-v1.5")
    )
    moss_tts_voice: str = field(default_factory=lambda: os.getenv("VIDEO_API_MOSS_TTS_VOICE", ""))
    moss_tts_reference_audio: str = field(default_factory=lambda: os.getenv("VIDEO_API_MOSS_TTS_REFERENCE_AUDIO", ""))
    moss_tts_reference_text: str = field(default_factory=lambda: os.getenv("VIDEO_API_MOSS_TTS_REFERENCE_TEXT", ""))
    moss_tts_consistent_voice: bool = field(
        default_factory=lambda: _bool_env("VIDEO_API_MOSS_TTS_CONSISTENT_VOICE", True)
    )
    moss_tts_device: str = field(default_factory=lambda: os.getenv("VIDEO_API_MOSS_TTS_DEVICE", "auto"))
    moss_tts_dtype: str = field(default_factory=lambda: os.getenv("VIDEO_API_MOSS_TTS_DTYPE", "auto"))
    moss_tts_command: str = field(default_factory=lambda: os.getenv("VIDEO_API_MOSS_TTS_COMMAND", ""))
    # Qwen3-TTS through the speech server (VIDEO_API_VOICE_ENGINE=qwen3-remote).
    # The Base model clones a voice-bank entry (WAV + exact reference_text).
    # Model and commit are sent with every batch; the server refuses (HTTP 409)
    # to synthesize with anything else, so the audio cache can trust them.
    qwen3_tts_model: str = field(
        default_factory=lambda: os.getenv("VIDEO_API_QWEN3_TTS_MODEL", "Qwen/Qwen3-TTS-12Hz-1.7B-Base")
    )
    qwen3_tts_model_revision: str = field(
        default_factory=lambda: os.getenv(
            "VIDEO_API_QWEN3_TTS_MODEL_REVISION", "fd4b254389122332181a7c3db7f27e918eec64e3"
        )
    )
    # Voice-bank id used when a request names no voice. "{language}" is replaced
    # by the job language, so the shipped narrator-<code> voices give every
    # Qwen3 language its own native default. A plain id = one voice for all.
    qwen3_tts_voice: str = field(
        default_factory=lambda: os.getenv("VIDEO_API_QWEN3_TTS_VOICE", "narrator-{language}")
    )
    # Resolved per job from the voice bank (apply_job_voice), never from env.
    qwen3_tts_reference_audio: str = ""
    qwen3_tts_reference_text: str = ""
    # Speech server (apps/tts-server) used by qwen3-remote and moss-remote: the
    # worker uploads segment texts and downloads WAVs. Default: the `tts`
    # service of the root compose stack; point it at a GPU host to offload.
    tts_server_url: str = field(default_factory=lambda: os.getenv("VIDEO_API_TTS_SERVER_URL", "http://tts:8100"))
    tts_server_api_key: str = field(
        default_factory=lambda: os.getenv("VIDEO_API_TTS_SERVER_API_KEY", "")
    )
    # Seconds the speech server may stay unreachable mid-job. A slow server that
    # answers is always waited for (command_timeout_seconds bounds the step).
    tts_server_timeout_seconds: int = field(
        default_factory=lambda: int(os.getenv("VIDEO_API_TTS_SERVER_TIMEOUT", "3600"))
    )
    openai_tts_model: str = field(
        default_factory=lambda: os.getenv("VIDEO_API_OPENAI_TTS_MODEL") or os.getenv("OPENAI_TTS_MODEL", "tts-1")
    )
    openai_tts_voice: str = field(
        default_factory=lambda: os.getenv("VIDEO_API_OPENAI_TTS_VOICE") or os.getenv("OPENAI_TTS_VOICE", "alloy")
    )
    openai_tts_format: str = field(default_factory=lambda: os.getenv("VIDEO_API_OPENAI_TTS_FORMAT", "wav"))
    openai_tts_speed: float = field(default_factory=lambda: float(os.getenv("VIDEO_API_OPENAI_TTS_SPEED", "1.0")))
    # 8 h: Qwen3-TTS on a Mac CPU measured RTF ~18-20, so a 12-min narration
    # (one voice command) takes ~4 h; 2x margin.
    command_timeout_seconds: int = field(
        default_factory=lambda: int(os.getenv("VIDEO_API_COMMAND_TIMEOUT_SECONDS", "28800"))
    )
    # Hard ceiling for one whole job (Celery soft/hard time limits). A job that
    # exceeds it raises SoftTimeLimitExceeded inside the pipeline (clean failure
    # in DB) and is killed 5 minutes later if it ignores that. 10 h: CPU voice
    # (~4 h measured for a 12-min Qwen3 narration on a Mac) plus render and LLM;
    # lower it on GPU setups.
    task_time_limit_seconds: int = field(
        default_factory=lambda: int(os.getenv("VIDEO_API_TASK_TIME_LIMIT_SECONDS", "36000"))
    )
    # A job whose DB row stopped moving for this long (worker killed mid-job,
    # OOM, host reboot) is marked failed by the API at startup so it never sits
    # in "running" forever. Floor: see stale_job_reap_hours.
    stale_job_hours: float = field(
        default_factory=lambda: float(os.getenv("VIDEO_API_STALE_JOB_HOURS", "6"))
    )
    # Comma-separated API keys. Empty (default) = authentication disabled, so
    # existing deployments keep working; set it to require X-API-Key on /v1/*.
    api_keys: tuple[str, ...] = field(
        default_factory=lambda: tuple(
            key.strip() for key in os.getenv("VIDEO_API_KEYS", "").split(",") if key.strip()
        )
    )
    # HMAC-SHA256 secret for webhook payloads (X-Video-API-Signature header).
    # Empty = webhooks are sent unsigned.
    webhook_secret: str = field(default_factory=lambda: os.getenv("VIDEO_API_WEBHOOK_SECRET", ""))
    # Workspace garbage collection / retention. Terminal jobs (completed,
    # cancelled, failed*) whose /data/jobs/<id> directory is older than this many
    # days get that directory deleted; the DB row is kept for history and its
    # artifact paths are cleared. Default 15 days. Set to 0 to disable retention
    # entirely (keep artifacts forever). The sweep runs both at API startup and
    # periodically in the worker (see gc_interval_hours / Celery beat), so a
    # long-lived server that never restarts still enforces the limit.
    job_ttl_days: float = field(default_factory=lambda: float(os.getenv("VIDEO_API_JOB_TTL_DAYS", "15")))
    # How often the worker's periodic GC runs (Celery beat), in hours. The GC is
    # cheap and idempotent, so a few times a day is plenty. Ignored when
    # job_ttl_days <= 0 (the task becomes a no-op).
    gc_interval_hours: float = field(
        default_factory=lambda: max(0.0, float(os.getenv("VIDEO_API_GC_INTERVAL_HOURS", "6")))
    )

    @property
    def stale_job_reap_hours(self) -> float:
        """Age at which the startup reaper fails a job that stopped moving.

        Never below two Celery hard limits (soft + 300 s, see celery_app): a job
        may sit unchanged for a whole limit while it runs or while it waits
        behind the running job, and a batch secondary waits for a master that
        may itself have waited that long."""
        # shortcut: a job with two or more jobs queued ahead of it (concurrency 1)
        # can still be reaped; count the active jobs ahead if that bites.
        return max(self.stale_job_hours, 2 * (self.task_time_limit_seconds + 300) / 3600)


@lru_cache
def get_settings() -> Settings:
    return Settings()


def apply_quality_profile(settings: Settings, profile: str) -> Settings:
    """Per-job overrides for the requested quality profile.

    - draft: fast iteration — Kokoro voice (~5x real-time on CPU), half-res
      render (QUALITY=ql), no visual review, fastest x264 preset, lenient final
      verify (no 1080p/fps assertion) and lenient quality gates (freeze + audio QC
      warn instead of failing, so an iteration never dies on them). Not for shipping.
    - standard (alias: final): the configured defaults — fatal freeze + audio QC
      gates, and visual review only if a vision model is configured.
    - high: standard + visual review forced on (requires VIDEO_API_VISION_MODEL;
      without a model it stays off). The gates are already fatal in standard, so
      nothing else to add here.
    """
    import dataclasses

    profile = (profile or "standard").strip().lower()
    if profile == "draft":
        return dataclasses.replace(
            settings,
            voice_engine="kokoro",
            visual_review_enabled=False,
            render_x264_preset="ultrafast",
            verify_freeze_fatal=False,
            audio_qc_fatal=False,
        )
    if profile == "high":
        return dataclasses.replace(
            settings,
            visual_review_enabled=bool(settings.visual_review_model),
        )
    return settings


def render_quality_for_profile(profile: str) -> str:
    """QUALITY env for the final render: draft renders half-res (ql)."""
    return "ql" if (profile or "").strip().lower() == "draft" else "qh"


def strict_final_verify_for_profile(profile: str) -> bool:
    """Draft renders are half-res by design — skip the 1080p/fps assertion."""
    return (profile or "").strip().lower() != "draft"
