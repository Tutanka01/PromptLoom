"""generate_voice_en.py --engine qwen3-remote against a stub HTTP speech server."""
from __future__ import annotations

import base64
import importlib.util
import io
import json
import shutil
import sys
import threading
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from video_api.pipeline.commands import CommandExecutionError, CommandRunner
from video_api.pipeline.voice import voice_infrastructure_error

_VOICE_SCRIPT = (
    Path(__file__).resolve().parents[3]
    / "videos"
    / "linux-fondamentaux"
    / "002-c-est-quoi-un-syscall"
    / "generate_voice_en.py"
)
_SEGMENTS = [
    {"key": "Scene1", "text": "Premier segment."},
    {"key": "Scene2", "text": "Second segment."},
]


def _load_voice_module():
    spec = importlib.util.spec_from_file_location("qwen3_generate_voice_en", _VOICE_SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _wav(frames: int = 2400) -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(24000)
        handle.writeframes(b"\x01\x00" * frames)
    return out.getvalue()


class _Server:
    """Minimal speech server: one batch job finishing a segment per poll."""

    def __init__(
        self, post_status: int = 202, post_body: dict | None = None, stall_polls: int = 0
    ) -> None:
        self.batches: list[dict] = []
        self.polls = 0
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):  # silence test output
                pass

            def _send(self, status: int, body: bytes, kind: str = "application/json") -> None:
                self.send_response(status)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):
                length = int(self.headers["Content-Length"])
                outer.batches.append(json.loads(self.rfile.read(length)))
                body = post_body or {"job_id": "j1", "status": "queued", "status_url": "/v1/jobs/j1"}
                self._send(post_status, json.dumps(body).encode())

            def do_GET(self):
                if self.path.endswith(".wav"):
                    return self._send(200, _wav(), "audio/wav")
                outer.polls += 1
                requested = outer.batches[-1]["segments"]
                done = min(max(0, outer.polls - stall_polls), len(requested))
                segments = [
                    {
                        "key": item["key"],
                        "status": "done" if index < done else "running",
                        "cached": False,
                        "duration_seconds": 0.1,
                        "wav_url": f"/v1/jobs/j1/audio/{item['key']}.wav",
                    }
                    for index, item in enumerate(requested)
                ]
                status = "completed" if done == len(requested) else "running"
                self._send(200, json.dumps({"status": status, "segments": segments}).encode())

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()


@pytest.fixture()
def voice(monkeypatch, tmp_path: Path):
    module = _load_voice_module()
    audio_dir = tmp_path / "audio" / "en"
    audio_dir.mkdir(parents=True)
    monkeypatch.setattr(module, "OUT_DIR", audio_dir)
    reference = tmp_path / "narrator-fr.wav"
    reference.write_bytes(_wav(1200))
    return module, audio_dir, reference


def _run(module, server_url: str, reference: Path, **overrides) -> None:
    kwargs = dict(
        server_url=server_url,
        api_key="",
        model_id="Qwen/Qwen3-TTS-12Hz-1.7B-Base",
        model_revision="fd4b254389122332181a7c3db7f27e918eec64e3",
        language="fr",
        reference_audio=str(reference),
        reference_text="Bonjour, ceci est ma voix.",
        force=False,
        timeout_seconds=30,
        poll_seconds=0,
    )
    kwargs.update(overrides)
    module.generate_qwen3_remote(_SEGMENTS, **kwargs)


def test_qwen3_remote_uploads_the_fixed_voice_and_downloads_every_segment(
    voice, capsys
) -> None:
    module, audio_dir, reference = voice
    server = _Server()
    try:
        _run(module, server.url + "/", reference)
    finally:
        server.httpd.shutdown()

    (batch,) = server.batches
    assert batch["model"] == "Qwen/Qwen3-TTS-12Hz-1.7B-Base"
    assert batch["model_revision"] == "fd4b254389122332181a7c3db7f27e918eec64e3"
    assert batch["language"] == "fr"
    assert batch["consistent_voice"] is False
    assert batch["reference_audio_b64"] == base64.b64encode(reference.read_bytes()).decode()
    assert batch["reference_text"] == "Bonjour, ceci est ma voix."
    assert [segment["key"] for segment in batch["segments"]] == ["Scene1", "Scene2"]
    for key in ("Scene1", "Scene2"):
        assert (audio_dir / f"{key}.wav").read_bytes() == _wav()
    out = capsys.readouterr().out
    assert out.count("Generating Qwen3 TTS segment") == 2


def test_qwen3_remote_never_uses_a_generated_segment_as_reference(voice) -> None:
    module, audio_dir, reference = voice
    (audio_dir / "Scene1.wav").write_bytes(_wav(999))  # cached locally
    server = _Server()
    try:
        _run(module, server.url, reference)
    finally:
        server.httpd.shutdown()
    (batch,) = server.batches
    assert [segment["key"] for segment in batch["segments"]] == ["Scene2"]
    assert batch["reference_audio_b64"] == base64.b64encode(reference.read_bytes()).decode()


def test_qwen3_remote_fails_clearly_without_a_voice(voice) -> None:
    module, _, reference = voice
    with pytest.raises(SystemExit, match="VIDEO_API_QWEN3_TTS_VOICE"):
        _run(module, "http://127.0.0.1:9", reference, reference_audio="")
    with pytest.raises(SystemExit, match="not found"):
        _run(module, "http://127.0.0.1:9", reference, reference_audio=str(reference) + ".gone")


def test_qwen3_remote_surfaces_an_engine_mismatch(voice) -> None:
    module, audio_dir, reference = voice
    server = _Server(
        post_status=409,
        post_body={"detail": "this server runs 'OpenMOSS-Team/MOSS-TTS-v1.5' (TTS_SERVER_ENGINE=moss)"},
    )
    try:
        with pytest.raises(RuntimeError, match="HTTP 409.*TTS_SERVER_ENGINE=moss"):
            _run(module, server.url, reference)
    finally:
        server.httpd.shutdown()
    assert not (audio_dir / "Scene1.wav").exists()


def test_qwen3_remote_fails_clearly_when_the_server_is_unreachable(voice) -> None:
    module, _, reference = voice
    with pytest.raises(RuntimeError, match="unreachable"):
        _run(module, "http://127.0.0.1:9", reference)


def test_qwen3_remote_waits_for_a_slow_server_that_still_answers(voice) -> None:
    # CPU synthesis: no segment for longer than the timeout is not a failure.
    module, audio_dir, reference = voice
    server = _Server(stall_polls=6)
    try:
        _run(module, server.url, reference, timeout_seconds=0.05, poll_seconds=0.02)
    finally:
        server.httpd.shutdown()
    assert server.polls > 6
    assert (audio_dir / "Scene2.wav").exists()


def test_qwen3_remote_timeout_bounds_how_long_the_server_stays_unreachable(
    voice, monkeypatch
) -> None:
    module, audio_dir, reference = voice
    server = _Server()
    real_request = module._request_json
    outage = {"polls": 2}

    def flaky(method, url, *args, **kwargs):
        if method == "GET" and outage["polls"]:
            outage["polls"] -= 1
            raise module.TTSServerUnreachable(f"TTS server unreachable at {url}: refused")
        return real_request(method, url, *args, **kwargs)

    monkeypatch.setattr(module, "_request_json", flaky)
    try:
        _run(module, server.url, reference)  # a short blip is tolerated
        assert (audio_dir / "Scene2.wav").exists()
        outage["polls"] = 10**9  # then the server goes away for good
        with pytest.raises(RuntimeError, match="unreachable for more than 0s"):
            _run(module, server.url, reference, force=True, timeout_seconds=0.2, poll_seconds=0.05)
    finally:
        server.httpd.shutdown()


@pytest.mark.parametrize("engine", ["qwen3-remote", "moss-remote"])
@pytest.mark.parametrize("failure", ["unreachable", "mismatch", "too-long"])
def test_the_worker_reads_a_tts_server_failure_off_the_voice_command(
    tmp_path: Path, engine: str, failure: str
) -> None:
    """Through the real script and command runner: only what a shorter
    narration cannot fix is reported to the worker as terminal."""
    shutil.copy(_VOICE_SCRIPT, tmp_path / "generate_voice_en.py")
    segments = json.dumps({"segments": _SEGMENTS})
    (tmp_path / "segments_en.json").write_text(segments, encoding="utf-8")
    reference = tmp_path / "narrator-fr.wav"
    reference.write_bytes(_wav(1200))
    server = None
    url = "http://127.0.0.1:9"
    if failure != "unreachable":
        status, detail = {
            "mismatch": (409, "this server runs another model (TTS_SERVER_ENGINE=moss)"),
            "too-long": (413, "segment 'Scene1' exceeds 2000 characters"),
        }[failure]
        server = _Server(post_status=status, post_body={"detail": detail})
        url = server.url
    args = [
        sys.executable, "generate_voice_en.py", "--engine", engine, "--tts-server-url", url,
        "--qwen3-reference-audio", str(reference), "--qwen3-reference-text", "Bonjour.",
    ]
    try:
        with pytest.raises(CommandExecutionError) as raised:
            CommandRunner(tmp_path / "logs", 60).run(args, cwd=tmp_path, log_name="voice.log")
    finally:
        if server is not None:
            server.httpd.shutdown()

    terminal = voice_infrastructure_error(raised.value)
    if failure == "too-long":
        assert terminal is None
    else:
        expected = "unreachable at" if failure == "unreachable" else "HTTP 409"
        assert terminal is not None and expected in str(terminal)
        assert str(terminal).startswith("TTS server")
