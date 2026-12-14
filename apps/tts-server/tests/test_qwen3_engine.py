"""Qwen3-TTS engine: selection, pinning, request handling and cache keys.

No GPU, torch or qwen_tts here: the model, huggingface_hub and soundfile are
replaced by fakes, the way test_engine.py fakes MOSS.
"""
from __future__ import annotations

import base64
import io
import json
import sys
import time
import types
import wave
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import tts_server.engine as engine_module
import tts_server.main as main_module
from tts_server.cache import AudioCache
from tts_server.config import (
    DEFAULT_MODEL_REVISION,
    MOSS_MODEL,
    QWEN3_MODEL,
    QWEN3_MODEL_REVISION,
    Settings,
)
from tts_server.engine import (
    QWEN3_GENERATION_PARAMETERS,
    FakeEngine,
    MossEngine,
    Qwen3Engine,
    create_engine,
)

AUTH = {"Authorization": "Bearer test-key"}
DIGEST = f"sha256:{'a' * 64}"


def _write_pcm16(path, samples, sample_rate, subtype=None) -> None:
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(sample_rate)
        handle.writeframes(b"\x00\x00" * len(samples))


@pytest.fixture()
def fake_soundfile(monkeypatch):
    module = types.ModuleType("soundfile")
    module.write = _write_pcm16
    monkeypatch.setitem(sys.modules, "soundfile", module)
    return module


class _FakeQwenModel:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    def generate_voice_clone(self, **kwargs):
        self.calls.append(kwargs)
        return [[0.0] * 4800 for _ in kwargs["text"]], 24000


def _cold_qwen3(settings: Settings) -> Qwen3Engine:
    engine = Qwen3Engine(settings)
    engine._device = "cuda"
    engine._dtype_name = "torch.bfloat16"
    engine._attention = "sdpa"
    engine._sample_rate = 24000
    return engine


# -- selection and pinning ---------------------------------------------------


def test_default_engine_is_qwen3_with_a_pinned_commit(monkeypatch, tmp_path) -> None:
    for name in ("TTS_SERVER_ENGINE", "TTS_SERVER_MODEL", "TTS_SERVER_MODEL_REVISION"):
        monkeypatch.delenv(name, raising=False)
    settings = Settings(data_dir=tmp_path)
    assert settings.engine == "qwen3"
    assert settings.model_id == QWEN3_MODEL == "Qwen/Qwen3-TTS-12Hz-1.7B-Base"
    assert settings.model_revision == QWEN3_MODEL_REVISION
    int(QWEN3_MODEL_REVISION, 16)
    assert len(QWEN3_MODEL_REVISION) == 40
    assert isinstance(create_engine(settings), Qwen3Engine)

    moss = Settings(engine=" MOSS ", data_dir=tmp_path)
    assert (moss.engine, moss.model_id, moss.model_revision) == (
        "moss",
        MOSS_MODEL,
        DEFAULT_MODEL_REVISION,
    )
    assert isinstance(create_engine(moss), MossEngine)
    assert isinstance(create_engine(Settings(fake_engine=True, data_dir=tmp_path)), FakeEngine)


def test_unknown_engine_and_unpinned_custom_model_are_refused(tmp_path) -> None:
    with pytest.raises(ValueError, match="TTS_SERVER_ENGINE"):
        Settings(engine="bark", data_dir=tmp_path)
    # A custom repo never inherits the default commit: it must be pinned.
    custom = Settings(model_id="someone/Qwen3-TTS-fork", data_dir=tmp_path)
    assert custom.model_revision == ""
    with pytest.raises(ValueError, match="explicit 40-character commit SHA"):
        Qwen3Engine(custom)._initialize()


def _fake_hub(monkeypatch, tmp_path: Path, tts_model_type: str = "base") -> list[dict]:
    snapshot = tmp_path / "snapshot"
    (snapshot / "speech_tokenizer").mkdir(parents=True)
    (snapshot / "config.json").write_text(json.dumps({"tts_model_type": tts_model_type}))
    (snapshot / "speech_tokenizer" / "config.json").write_text(
        json.dumps({"output_sample_rate": 24000})
    )
    calls: list[dict] = []

    def snapshot_download(**kwargs):
        calls.append(kwargs)
        return str(snapshot)

    hub = types.ModuleType("huggingface_hub")
    hub.snapshot_download = snapshot_download
    monkeypatch.setitem(sys.modules, "huggingface_hub", hub)
    monkeypatch.setitem(sys.modules, "torch", types.ModuleType("torch"))
    monkeypatch.setattr(engine_module, "_select_torch_device", lambda requested: "cuda")
    monkeypatch.setattr(engine_module, "_select_moss_dtype", lambda requested, device: "bf16")
    monkeypatch.setattr(engine_module, "_resolve_attn_implementation", lambda d, t: "sdpa")
    return calls


def test_qwen3_load_pins_the_revision_and_loads_a_local_snapshot(monkeypatch, tmp_path) -> None:
    hub_calls = _fake_hub(monkeypatch, tmp_path)
    loaded: dict = {}

    class _Qwen3TTSModel:
        @staticmethod
        def from_pretrained(path, **kwargs):
            loaded["args"] = (path, kwargs)
            return _FakeQwenModel()

    qwen_tts = types.ModuleType("qwen_tts")
    qwen_tts.Qwen3TTSModel = _Qwen3TTSModel
    monkeypatch.setitem(sys.modules, "qwen_tts", qwen_tts)

    engine = Qwen3Engine(Settings(data_dir=tmp_path, image_digest=DIGEST))
    engine._load()

    # Probe: weight-free pinned snapshot; load: full pinned snapshot.
    assert hub_calls[0] == {
        "repo_id": QWEN3_MODEL,
        "revision": QWEN3_MODEL_REVISION,
        "ignore_patterns": ["*.safetensors", "*.bin", "*.pt", "*.pth", "*.onnx"],
    }
    assert hub_calls[1] == {"repo_id": QWEN3_MODEL, "revision": QWEN3_MODEL_REVISION}
    path, kwargs = loaded["args"]
    assert path == str(tmp_path / "snapshot")
    assert kwargs == {"device_map": "cuda:0", "dtype": "bf16", "attn_implementation": "sdpa"}
    profile = engine._build_synthesis_profile()
    assert profile["engine"] == "qwen3"
    assert profile["model"]["revision"] == QWEN3_MODEL_REVISION
    assert profile["audio_format"]["sample_rate"] == 24000
    assert profile["generation"]["sampling"] == QWEN3_GENERATION_PARAMETERS


def test_an_image_built_for_the_other_engine_fails_at_boot(monkeypatch, tmp_path) -> None:
    # The image carries one engine's dependency set (Dockerfile build arg).
    _fake_hub(monkeypatch, tmp_path)
    monkeypatch.setitem(sys.modules, "qwen_tts", None)  # import qwen_tts -> ImportError
    with pytest.raises(RuntimeError, match="TTS_SERVER_ENGINE=qwen3 in .env"):
        Qwen3Engine(Settings(data_dir=tmp_path, image_digest=DIGEST))._initialize()

    monkeypatch.setattr(
        engine_module,
        "_package_version",
        lambda name: "4.57.3" if name == "transformers" else None,
    )
    moss = MossEngine(Settings(engine="moss", data_dir=tmp_path, image_digest=DIGEST))
    with pytest.raises(RuntimeError, match="TTS_SERVER_ENGINE=moss in .env"):
        moss._initialize()


def test_qwen3_refuses_a_checkpoint_that_cannot_clone(monkeypatch, tmp_path) -> None:
    _fake_hub(monkeypatch, tmp_path, tts_model_type="voice_design")
    engine = Qwen3Engine(Settings(data_dir=tmp_path, image_digest=DIGEST))
    with pytest.raises(ValueError, match="not a Qwen3-TTS Base"):
        engine._initialize()


# -- cache keys --------------------------------------------------------------


def test_qwen3_and_moss_cache_profiles_never_collide(tmp_path) -> None:
    qwen3 = _cold_qwen3(Settings(data_dir=tmp_path, image_digest=DIGEST))
    moss = MossEngine(Settings(engine="moss", data_dir=tmp_path, image_digest=DIGEST))
    moss._device, moss._dtype_name, moss._attention, moss._sample_rate = (
        "cuda",
        "torch.bfloat16",
        "sdpa",
        24000,
    )
    qwen3_profile = qwen3._build_synthesis_profile()
    moss_profile = moss._build_synthesis_profile()
    assert AudioCache.engine_profile_id(qwen3_profile) != AudioCache.engine_profile_id(moss_profile)

    def key(profile, reference_text=None):
        return AudioCache.identity(
            engine_profile=profile,
            language="en",
            text="Same text.",
            reference_hash="0" * 64,
            reference_text=reference_text,
        )[1]

    assert key(qwen3_profile, "Hello.") != key(moss_profile)
    # The transcript (and its absence: x-vector-only mode) is a synthesis input.
    assert key(qwen3_profile, "Hello.") != key(qwen3_profile, "Bonjour.")
    assert key(qwen3_profile, "") != key(qwen3_profile, "Hello.")


# -- HTTP request handling ---------------------------------------------------


@pytest.fixture()
def qwen3_client(tmp_path: Path, monkeypatch, fake_soundfile):
    settings = Settings(
        api_keys=("test-key",),
        data_dir=tmp_path / "data",
        image_digest=DIGEST,
    )
    engine = _cold_qwen3(settings)
    model = _FakeQwenModel()
    engine._initialize = lambda: None
    engine._load = lambda: setattr(engine, "_model", model)
    monkeypatch.setattr(main_module, "create_engine", lambda _settings: engine)
    with TestClient(main_module.create_app(settings)) as client:
        deadline = time.monotonic() + 10
        while engine.synthesis_profile() is None:
            assert time.monotonic() < deadline, "engine probe never completed"
            time.sleep(0.05)
        client.model = model
        yield client


def _wait(client: TestClient, job_id: str) -> dict:
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        state = client.get(f"/v1/jobs/{job_id}", headers=AUTH).json()
        if state["status"] in {"completed", "failed"}:
            return state
        time.sleep(0.05)
    raise AssertionError("job never reached a terminal state")


def _payload(**overrides) -> dict:
    payload = {
        "model": QWEN3_MODEL,
        "model_revision": QWEN3_MODEL_REVISION,
        "language": "fr",
        "consistent_voice": False,
        "reference_audio_b64": base64.b64encode(b"RIFFvoice").decode("ascii"),
        "reference_text": "Bonjour, ceci est ma voix.",
        "segments": [
            {"key": "Scene1", "text": "Le noyau arbitre le matériel."},
            {"key": "Scene2", "text": "Un appel système franchit la frontière."},
        ],
    }
    payload.update(overrides)
    return payload


def test_healthz_reports_the_qwen3_engine(qwen3_client: TestClient) -> None:
    body = qwen3_client.get("/healthz").json()
    assert body["engine"] == "qwen3"
    assert body["model"] == QWEN3_MODEL
    assert "codec_model" not in body


def test_qwen3_requires_a_reference_clip(qwen3_client: TestClient) -> None:
    response = qwen3_client.post(
        "/v1/tts/batch", json=_payload(reference_audio_b64=None), headers=AUTH
    )
    assert response.status_code == 422
    assert "reference_audio_b64" in response.json()["detail"]
    sync = qwen3_client.post("/v1/tts", json={"text": "Hi.", "language": "en"}, headers=AUTH)
    assert sync.status_code == 422


def test_qwen3_rejects_arabic_and_names_moss(qwen3_client: TestClient) -> None:
    response = qwen3_client.post("/v1/tts/batch", json=_payload(language="ar"), headers=AUTH)
    assert response.status_code == 422
    assert "TTS_SERVER_ENGINE=moss" in response.json()["detail"]


def test_moss_client_is_refused_by_a_qwen3_server(qwen3_client: TestClient) -> None:
    response = qwen3_client.post("/v1/tts/batch", json=_payload(model=MOSS_MODEL), headers=AUTH)
    assert response.status_code == 409
    assert "TTS_SERVER_ENGINE=qwen3" in response.json()["detail"]


def test_every_segment_clones_the_same_reference_with_its_transcript(
    qwen3_client: TestClient,
) -> None:
    response = qwen3_client.post("/v1/tts/batch", json=_payload(), headers=AUTH)
    assert response.status_code == 202, response.text
    state = _wait(qwen3_client, response.json()["job_id"])
    assert state["status"] == "completed", state

    calls = qwen3_client.model.calls
    assert [call["text"] for call in calls] == [
        ["Le noyau arbitre le matériel."],
        ["Un appel système franchit la frontière."],
    ]
    for call in calls:
        assert call["ref_audio"].endswith("reference.wav")  # never a generated segment
        assert call["ref_text"] == "Bonjour, ceci est ma voix."
        assert call["x_vector_only_mode"] is False
        assert call["language"] == "French"
        assert call["temperature"] == QWEN3_GENERATION_PARAMETERS["temperature"]
        assert 0 < call["max_new_tokens"] <= 4096

    wav = qwen3_client.get(state["segments"][0]["wav_url"], headers=AUTH)
    with wave.open(io.BytesIO(wav.content)) as handle:
        assert (handle.getnchannels(), handle.getsampwidth(), handle.getframerate()) == (1, 2, 24000)


def test_transcript_is_part_of_the_cache_key(qwen3_client: TestClient) -> None:
    first = qwen3_client.post("/v1/tts/batch", json=_payload(), headers=AUTH)
    first_state = _wait(qwen3_client, first.json()["job_id"])
    calls = len(qwen3_client.model.calls)

    same = qwen3_client.post("/v1/tts/batch", json=_payload(), headers=AUTH)
    assert same.json()["status"] == "completed"  # admission cache hit
    assert len(qwen3_client.model.calls) == calls

    other = qwen3_client.post(
        "/v1/tts/batch", json=_payload(reference_text="Une autre phrase."), headers=AUTH
    )
    other_state = _wait(qwen3_client, other.json()["job_id"])
    assert len(qwen3_client.model.calls) == calls + 2
    assert {s["synthesis_profile_id"] for s in other_state["segments"]}.isdisjoint(
        {s["synthesis_profile_id"] for s in first_state["segments"]}
    )


def test_missing_transcript_uses_the_explicit_x_vector_fallback(qwen3_client: TestClient) -> None:
    response = qwen3_client.post(
        "/v1/tts/batch", json=_payload(reference_text=None), headers=AUTH
    )
    assert _wait(qwen3_client, response.json()["job_id"])["status"] == "completed"
    call = qwen3_client.model.calls[-1]
    assert call["x_vector_only_mode"] is True
    assert call["ref_text"] is None


def test_a_short_segment_that_runs_to_the_batch_cap_fails_the_job(qwen3_client: TestClient) -> None:
    long_text = "Une phrase assez longue pour budgéter beaucoup de jetons. " * 12

    def generate(**kwargs):
        # The short text never stops: it fills the (longest text's) batch cap.
        seconds = [30.0 if len(text) < 100 else 5.0 for text in kwargs["text"]]
        return [[0.0] * int(24000 * s) for s in seconds], 24000

    qwen3_client.model.generate_voice_clone = generate
    payload = _payload(segments=[{"key": "Short", "text": "Court."}, {"key": "Long", "text": long_text}])
    job_id = qwen3_client.post("/v1/tts/batch", json=payload, headers=AUTH).json()["job_id"]
    state = _wait(qwen3_client, job_id)
    assert state["status"] == "failed"
    assert "failed to stop" in state["error"]
    # Nothing was cached: the same request still misses and fails again.
    job_id = qwen3_client.post("/v1/tts/batch", json=payload, headers=AUTH).json()["job_id"]
    assert _wait(qwen3_client, job_id)["status"] == "failed"


def test_normal_speech_is_far_below_the_divergence_threshold(qwen3_client: TestClient) -> None:
    text = "Le noyau arbitre le matériel. " * 10  # ~300 chars, ~25 s of speech
    qwen3_client.model.generate_voice_clone = lambda **kw: ([[0.0] * 24000 * 25 for _ in kw["text"]], 24000)
    payload = _payload(segments=[{"key": "A", "text": text}])
    job_id = qwen3_client.post("/v1/tts/batch", json=payload, headers=AUTH).json()["job_id"]
    assert _wait(qwen3_client, job_id)["status"] == "completed"


def test_slow_chinese_narration_is_not_flagged_as_a_runaway(qwen3_client: TestClient) -> None:
    text = "内核负责在硬件和程序之间进行调度和管理。" * 5  # 100 chars
    assert engine_module.estimate_new_tokens(text, 4096) > 100 / 3 * 12.5  # budget covers 3 chars/s
    seconds = len(text) / 3.0  # slow Chinese pace
    qwen3_client.model.generate_voice_clone = lambda **kw: (
        [[0.0] * int(24000 * seconds) for _ in kw["text"]],
        24000,
    )
    payload = _payload(language="zh", segments=[{"key": "A", "text": text}])
    job_id = qwen3_client.post("/v1/tts/batch", json=payload, headers=AUTH).json()["job_id"]
    assert _wait(qwen3_client, job_id)["status"] == "completed"
