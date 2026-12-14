"""qwen3-remote: default engine, command/env, cache fingerprint, voices, languages."""
from __future__ import annotations

import dataclasses
import json

import pytest
from fastapi.testclient import TestClient

import video_api.main as main_module
from video_api.capabilities import capabilities_payload, languages_for_family
from video_api.config import Settings, apply_quality_profile
from video_api.pipeline.voice import voice_command_for_settings, voice_signature
from video_api.voices import (
    VoiceSelectionError,
    apply_job_voice,
    engine_family_for_profile,
    resolve_voice,
    voices_payload,
)

REVISION = "fd4b254389122332181a7c3db7f27e918eec64e3"


def _bank(tmp_path, **voices: dict):
    bank = tmp_path / "voice-bank"
    bank.mkdir(exist_ok=True)
    for voice_id, sidecar in voices.items():
        (bank / f"{voice_id}.wav").write_bytes(b"RIFFfakewav")
        (bank / f"{voice_id}.json").write_text(json.dumps(sidecar), encoding="utf-8")
    return bank


def _qwen3(**overrides) -> Settings:
    base = {"voice_engine": "qwen3-remote", "tts_server_url": "http://tts:8100"}
    base.update(overrides)
    return Settings(**base)


# -- engine selection --------------------------------------------------------


def test_qwen3_remote_is_the_default_and_draft_still_forces_kokoro(monkeypatch) -> None:
    for name in ("VIDEO_API_VOICE_ENGINE", "VIDEO_API_TTS_SERVER_URL", "VIDEO_API_QWEN3_TTS_VOICE"):
        monkeypatch.delenv(name, raising=False)
    settings = Settings()
    assert settings.voice_engine == "qwen3-remote"
    assert settings.tts_server_url == "http://tts:8100"
    assert settings.qwen3_tts_model == "Qwen/Qwen3-TTS-12Hz-1.7B-Base"
    assert settings.qwen3_tts_model_revision == REVISION
    assert settings.qwen3_tts_voice == "narrator-{language}"
    assert engine_family_for_profile(settings, "standard") == "qwen3"
    assert apply_quality_profile(settings, "draft").voice_engine == "kokoro"


def test_qwen3_remote_command_carries_everything_that_shapes_the_audio() -> None:
    settings = _qwen3(
        voice_language="fr",
        tts_server_api_key="secret",
        tts_server_timeout_seconds=1800,
        qwen3_tts_reference_audio="/data/voices/narrator-fr.wav",
        qwen3_tts_reference_text="Bonjour.",
        voice_tail_padding=0.9,
    )
    args, env = voice_command_for_settings(settings)
    assert args == [
        "python",
        "generate_voice_en.py",
        "--engine",
        "qwen3-remote",
        "--qwen3-model",
        "Qwen/Qwen3-TTS-12Hz-1.7B-Base",
        "--qwen3-model-revision",
        REVISION,
        "--qwen3-language",
        "fr",
        "--tail-padding",
        "0.900",
    ]
    assert "secret" not in " ".join(args)
    assert env == {
        "VIDEO_API_TTS_SERVER_URL": "http://tts:8100",
        "VIDEO_API_TTS_SERVER_API_KEY": "secret",
        "VIDEO_API_TTS_SERVER_TIMEOUT": "1800",
        "VIDEO_API_QWEN3_TTS_REFERENCE_AUDIO": "/data/voices/narrator-fr.wav",
        "VIDEO_API_QWEN3_TTS_REFERENCE_TEXT": "Bonjour.",
    }


def test_qwen3_remote_requires_a_server_url() -> None:
    with pytest.raises(ValueError, match="VIDEO_API_TTS_SERVER_URL"):
        voice_command_for_settings(_qwen3(tts_server_url=""))


@pytest.mark.parametrize(
    "change",
    [
        {"voice_engine": "moss-remote"},
        {"qwen3_tts_model": "Qwen/Qwen3-TTS-12Hz-0.6B-Base"},
        {"qwen3_tts_model_revision": "0" * 40},
        {"qwen3_tts_reference_audio": "/data/voices/other.wav"},
        {"qwen3_tts_reference_text": "Une autre transcription."},
        {"voice_language": "en"},
    ],
)
def test_qwen3_fingerprint_changes_with_what_shapes_the_audio(change: dict) -> None:
    base = dict(
        voice_language="fr",
        qwen3_tts_reference_audio="/data/voices/narrator-fr.wav",
        qwen3_tts_reference_text="Bonjour.",
    )
    assert voice_signature(_qwen3(**base)) != voice_signature(_qwen3(**{**base, **change}))


def test_qwen3_fingerprint_ignores_server_location_secret_and_padding() -> None:
    a = _qwen3(tts_server_url="http://tts:8100", tts_server_api_key="k1", voice_tail_padding=0.45)
    b = _qwen3(
        tts_server_url="http://dgx.lan:8100",
        tts_server_api_key="k2",
        tts_server_timeout_seconds=60,
        voice_tail_padding=0.9,
    )
    assert voice_signature(a) == voice_signature(b)


# -- voices ------------------------------------------------------------------


def test_job_without_voice_uses_the_native_narrator_of_its_language(tmp_path) -> None:
    bank = _bank(
        tmp_path,
        **{
            "narrator-fr": {"languages": ["fr"], "reference_text": "Bonjour."},
            "narrator-en": {"languages": ["en"], "reference_text": "Hello."},
        },
    )
    settings = _qwen3(voice_bank_dir=str(bank), voice_language="fr")
    adjusted = apply_job_voice(settings, None)
    assert adjusted.qwen3_tts_reference_audio.endswith("narrator-fr.wav")
    assert adjusted.qwen3_tts_reference_text == "Bonjour."
    english = apply_job_voice(dataclasses.replace(settings, voice_language="en"), None)
    assert english.qwen3_tts_reference_text == "Hello."
    # A fixed voice id overrides the per-language template.
    fixed = apply_job_voice(dataclasses.replace(settings, qwen3_tts_voice="narrator-en"), None)
    assert fixed.qwen3_tts_reference_audio.endswith("narrator-en.wav")


def test_explicit_voice_wins_and_changes_the_fingerprint(tmp_path) -> None:
    bank = _bank(
        tmp_path,
        **{"narrator-fr": {"reference_text": "Bonjour."}, "sarah": {"reference_text": "Salut."}},
    )
    settings = _qwen3(voice_bank_dir=str(bank), voice_language="fr")
    default = apply_job_voice(settings, None)
    chosen = apply_job_voice(settings, "sarah")
    assert chosen.qwen3_tts_reference_audio.endswith("sarah.wav")
    assert voice_signature(chosen) != voice_signature(default)


@pytest.mark.parametrize("configured", ["", "narrator-{language}"])
def test_missing_voice_fails_the_job_clearly(tmp_path, configured: str) -> None:
    settings = _qwen3(
        voice_bank_dir=str(tmp_path / "empty"), qwen3_tts_voice=configured, voice_language="de"
    )
    with pytest.raises(VoiceSelectionError, match="VIDEO_API_QWEN3_TTS_VOICE"):
        apply_job_voice(settings, None)


def test_voices_payload_marks_each_language_narrator_as_default(tmp_path) -> None:
    bank = _bank(
        tmp_path,
        **{"narrator-fr": {"languages": ["fr"]}, "narrator-es": {"languages": ["es"]}, "sarah": {}},
    )
    payload = voices_payload(_qwen3(voice_bank_dir=str(bank)))
    assert payload["engine"] == "qwen3"
    qwen3 = {v["id"]: v for v in payload["voices"] if v["engine"] == "qwen3"}
    assert {voice_id for voice_id, v in qwen3.items() if v["is_default"]} == {
        "narrator-fr",
        "narrator-es",
    }
    assert resolve_voice(_qwen3(voice_bank_dir=str(bank)), "standard", "sarah", ["en"]).engine == (
        "qwen3"
    )


# -- languages ---------------------------------------------------------------


def test_qwen3_languages_come_from_the_model_card() -> None:
    assert languages_for_family("qwen3") == ["zh", "en", "de", "es", "fr", "it", "pt", "ru"]
    payload = capabilities_payload(_qwen3())
    assert "ar" not in payload["languages_by_profile"]["standard"]
    assert payload["languages_by_profile"]["draft"] == ["en", "fr"]


@pytest.fixture()
def client(monkeypatch) -> TestClient:
    class _Task:
        def delay(self, job_id):  # noqa: ARG002
            return type("R", (), {"id": "stub"})()

    monkeypatch.setattr(main_module, "run_video_job", _Task())
    monkeypatch.setattr(
        main_module, "settings", dataclasses.replace(main_module.settings, voice_engine="qwen3-remote")
    )
    with TestClient(main_module.app) as test_client:
        yield test_client


def test_arabic_job_is_rejected_and_names_moss(client: TestClient) -> None:
    response = client.post(
        "/v1/videos",
        json={"prompt": "Explain how virtual memory works", "language": "ar"},
    )
    assert response.status_code == 422
    detail = response.json()["detail"]
    assert "'qwen3'" in detail and "ar" in detail and "moss-remote" in detail


def test_batch_with_one_unsupported_language_is_rejected(client: TestClient) -> None:
    response = client.post(
        "/v1/videos",
        json={"prompt": "Explain how virtual memory works", "languages": ["fr", "ar"]},
    )
    assert response.status_code == 422


def test_draft_language_rejection_points_to_the_standard_profile(client: TestClient) -> None:
    response = client.post(
        "/v1/videos",
        json={
            "prompt": "Explain how virtual memory works",
            "language": "es",
            "quality_profile": "draft",
        },
    )
    assert response.status_code == 422
    assert "standard" in response.json()["detail"]


def test_supported_language_is_accepted(client: TestClient) -> None:
    response = client.post(
        "/v1/videos", json={"prompt": "Explain how virtual memory works", "language": "es"}
    )
    assert response.status_code == 202, response.text
