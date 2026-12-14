from __future__ import annotations

import pytest

from video_api import config
from video_api.config import Settings, apply_quality_profile


def test_settings_reads_environment_when_instantiated(monkeypatch):
    monkeypatch.setenv("OPENAI_BASE_URL", "https://example.test/v1")
    settings = Settings()

    assert settings.openai_base_url == "https://example.test/v1"


def test_settings_reads_openai_tts_environment(monkeypatch):
    monkeypatch.setenv("VIDEO_API_VOICE_ENGINE", "openai")
    monkeypatch.setenv("VIDEO_API_OPENAI_TTS_MODEL", "local-tts")
    monkeypatch.setenv("VIDEO_API_OPENAI_TTS_VOICE", "narrator")
    monkeypatch.setenv("VIDEO_API_OPENAI_TTS_FORMAT", "wav")
    monkeypatch.setenv("VIDEO_API_OPENAI_TTS_SPEED", "0.95")

    settings = Settings()

    assert settings.voice_engine == "openai"
    assert settings.openai_tts_model == "local-tts"
    assert settings.openai_tts_voice == "narrator"
    assert settings.openai_tts_format == "wav"
    assert settings.openai_tts_speed == 0.95


def test_settings_reads_moss_tts_environment(monkeypatch):
    monkeypatch.setenv("VIDEO_API_VOICE_ENGINE", "moss")
    monkeypatch.setenv("VIDEO_API_MOSS_TTS_MODEL", "OpenMOSS-Team/MOSS-TTS-v1.5")
    monkeypatch.setenv("VIDEO_API_MOSS_TTS_VOICE", "speaker-a")
    monkeypatch.setenv("VIDEO_API_MOSS_TTS_REFERENCE_AUDIO", "/data/ref.wav")
    monkeypatch.setenv("VIDEO_API_MOSS_TTS_REFERENCE_TEXT", "Reference text")
    monkeypatch.setenv("VIDEO_API_MOSS_TTS_CONSISTENT_VOICE", "0")
    monkeypatch.setenv("VIDEO_API_MOSS_TTS_DEVICE", "cpu")
    monkeypatch.setenv("VIDEO_API_MOSS_TTS_DTYPE", "bfloat16")
    monkeypatch.setenv("VIDEO_API_MOSS_TTS_COMMAND", "python -m moss_tts --output {output}")

    settings = Settings()

    assert settings.voice_engine == "moss"
    assert settings.moss_tts_model == "OpenMOSS-Team/MOSS-TTS-v1.5"
    assert settings.moss_tts_voice == "speaker-a"
    assert settings.moss_tts_reference_audio == "/data/ref.wav"
    assert settings.moss_tts_reference_text == "Reference text"
    assert settings.moss_tts_consistent_voice is False
    assert settings.moss_tts_device == "cpu"
    assert settings.moss_tts_dtype == "bfloat16"
    assert settings.moss_tts_command == "python -m moss_tts --output {output}"


def test_retention_defaults_to_fifteen_days(monkeypatch):
    monkeypatch.delenv("VIDEO_API_JOB_TTL_DAYS", raising=False)
    monkeypatch.delenv("VIDEO_API_GC_INTERVAL_HOURS", raising=False)

    settings = Settings()

    assert settings.job_ttl_days == 15
    assert settings.gc_interval_hours == 6


def test_retention_reads_environment(monkeypatch):
    monkeypatch.setenv("VIDEO_API_JOB_TTL_DAYS", "7")
    monkeypatch.setenv("VIDEO_API_GC_INTERVAL_HOURS", "12")

    settings = Settings()

    assert settings.job_ttl_days == 7
    assert settings.gc_interval_hours == 12


def test_quality_gates_are_fatal_by_default_on_both_engines(monkeypatch):
    monkeypatch.delenv("VIDEO_API_FREEZE_FATAL", raising=False)
    monkeypatch.delenv("VIDEO_API_AUDIO_QC_FATAL", raising=False)

    monkeypatch.setenv("VIDEO_API_RENDER_ENGINE", "manim")
    settings = Settings()
    assert settings.verify_freeze_fatal is True
    assert settings.audio_qc_fatal is True

    monkeypatch.setenv("VIDEO_API_RENDER_ENGINE", "remotion")
    settings = Settings()
    assert settings.verify_freeze_fatal is True
    assert settings.audio_qc_fatal is True


def test_voice_mastering_enabled_by_default(monkeypatch):
    monkeypatch.delenv("VIDEO_API_VOICE_MASTERING_ENABLED", raising=False)
    assert Settings().voice_mastering_enabled is True

    monkeypatch.setenv("VIDEO_API_VOICE_MASTERING_ENABLED", "0")
    assert Settings().voice_mastering_enabled is False


def test_quality_gates_respect_env_overrides(monkeypatch):
    monkeypatch.setenv("VIDEO_API_FREEZE_FATAL", "0")
    monkeypatch.setenv("VIDEO_API_AUDIO_QC_FATAL", "0")
    settings = Settings()
    assert settings.verify_freeze_fatal is False
    assert settings.audio_qc_fatal is False

    monkeypatch.setenv("VIDEO_API_FREEZE_FATAL", "1")
    monkeypatch.setenv("VIDEO_API_AUDIO_QC_FATAL", "1")
    settings = Settings()
    assert settings.verify_freeze_fatal is True
    assert settings.audio_qc_fatal is True


def test_draft_profile_relaxes_quality_gates(monkeypatch):
    monkeypatch.delenv("VIDEO_API_FREEZE_FATAL", raising=False)
    monkeypatch.delenv("VIDEO_API_AUDIO_QC_FATAL", raising=False)
    draft = apply_quality_profile(Settings(), "draft")
    assert draft.verify_freeze_fatal is False
    assert draft.audio_qc_fatal is False


def test_standard_and_high_profiles_keep_fatal_gates(monkeypatch):
    monkeypatch.delenv("VIDEO_API_FREEZE_FATAL", raising=False)
    monkeypatch.delenv("VIDEO_API_AUDIO_QC_FATAL", raising=False)

    standard = apply_quality_profile(Settings(), "standard")
    assert standard.verify_freeze_fatal is True
    assert standard.audio_qc_fatal is True

    high = apply_quality_profile(Settings(), "high")
    assert high.verify_freeze_fatal is True
    assert high.audio_qc_fatal is True


def test_dotenv_loads_missing_values_without_overriding(monkeypatch, tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text(
        "\n".join(
            [
                "OPENAI_BASE_URL=https://from-file.test/v1",
                "OPENAI_MODEL='model-from-file'",
                "OPENAI_API_KEY=key-from-file # inline comment",
            ]
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("VIDEO_API_ENV_FILE", str(env_file))
    monkeypatch.setenv("OPENAI_MODEL", "model-from-process")
    monkeypatch.delenv("OPENAI_BASE_URL", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)

    config._load_dotenv_if_present()

    assert Settings().openai_base_url == "https://from-file.test/v1"
    assert Settings().openai_model == "model-from-process"
    assert Settings().openai_api_key == "key-from-file"


def test_manim_render_jobs_falls_back_to_auto_on_a_bad_value(monkeypatch, caplog):
    """A typo must be caught here, at settings load, with a warning: raising it
    later (inside _start_speculative_render) would abort the job while the
    background voice thread is still running."""
    for bad in ("4cpu", "-2", "", "   "):
        monkeypatch.setenv("VIDEO_API_MANIM_RENDER_JOBS", bad)
        assert Settings().manim_render_jobs == "auto"

    monkeypatch.setenv("VIDEO_API_MANIM_RENDER_JOBS", "4cpu")
    with caplog.at_level("WARNING", logger="video_api.config"):
        Settings()
    assert "config.manim_render_jobs.invalid" in caplog.text

    monkeypatch.setenv("VIDEO_API_MANIM_RENDER_JOBS", " 4 ")
    assert Settings().manim_render_jobs == "4"
    monkeypatch.setenv("VIDEO_API_MANIM_RENDER_JOBS", "0")
    assert Settings().manim_render_jobs == "auto"


def test_fps_knobs_fall_back_to_their_default_on_a_bad_value(monkeypatch, caplog):
    """Same rule as VIDEO_API_MANIM_RENDER_JOBS: a typo degrades to the documented
    default at load instead of raising while a job is already running."""
    for bad in ("30fps", "-1", "0", "auto"):
        monkeypatch.setenv("VIDEO_API_RENDER_FPS", bad)
        assert Settings().render_fps == 30
        monkeypatch.setenv("VIDEO_API_MANIM_RENDER_FPS", bad)
        assert Settings().manim_render_fps == 60

    monkeypatch.setenv("VIDEO_API_MANIM_RENDER_FPS", "60fps")
    with caplog.at_level("WARNING", logger="video_api.config"):
        Settings()
    assert "config.int.invalid" in caplog.text

    monkeypatch.setenv("VIDEO_API_MANIM_RENDER_FPS", " 30 ")
    assert Settings().manim_render_fps == 30


def test_manim_render_fps_keeps_the_preset_rate_by_default(monkeypatch):
    """60 is the -qh preset's own frame rate: the Manim output is unchanged unless
    the operator asks for 30."""
    monkeypatch.delenv("VIDEO_API_MANIM_RENDER_FPS", raising=False)
    assert Settings().manim_render_fps == 60


def test_voice_render_overlap_is_off_by_default(monkeypatch):
    """Speculative Manim render: opt-in until it is measured on a real job."""
    monkeypatch.delenv("VIDEO_API_VOICE_RENDER_OVERLAP", raising=False)
    assert Settings().voice_render_overlap is False
    monkeypatch.setenv("VIDEO_API_VOICE_RENDER_OVERLAP", "1")
    assert Settings().voice_render_overlap is True


def test_stale_job_reaper_never_fails_a_job_within_two_task_time_limits(monkeypatch):
    monkeypatch.delenv("VIDEO_API_STALE_JOB_HOURS", raising=False)
    monkeypatch.delenv("VIDEO_API_TASK_TIME_LIMIT_SECONDS", raising=False)
    # 10 h CPU limit (+5 min hard kill): running, or queued behind the running job.
    assert Settings().stale_job_reap_hours == pytest.approx(2 * 36300 / 3600)
    assert Settings(stale_job_hours=48).stale_job_reap_hours == 48
    # A GPU deployment with a 1 h limit keeps VIDEO_API_STALE_JOB_HOURS.
    assert Settings(task_time_limit_seconds=3600).stale_job_reap_hours == 6


def test_remotion_is_the_default_render_engine(monkeypatch):
    monkeypatch.delenv("VIDEO_API_RENDER_ENGINE", raising=False)
    assert Settings().render_engine == "remotion"
    monkeypatch.setenv("VIDEO_API_RENDER_ENGINE", "manim")
    assert Settings().render_engine == "manim"
