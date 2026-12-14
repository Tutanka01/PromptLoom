"""Remotion TSX reuse across repairs, and the voice running during scene coding."""
from __future__ import annotations

import dataclasses
import json
import threading
import time
from pathlib import Path
from subprocess import CompletedProcess
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest

from video_api.config import Settings
from video_api.db import SessionLocal
from video_api.models import VideoJob
from video_api.pipeline.commands import CommandExecutionError
from video_api.pipeline.engine import RemotionEngine
from video_api.pipeline.llm import LLMClient
from video_api.pipeline.production import JobCancelled
from video_api.pipeline.remotion_blueprint import fake_remotion_blueprint
from video_api.pipeline.substep import TTSSegmentReporter
from video_api.pipeline.voice import TTS_SERVER_ERROR_MARKER, VoiceInfrastructureError
from video_api.schemas import RemotionBlueprint

from .test_pipeline_flow import _pipeline

_REPO_ROOT = Path(__file__).resolve().parents[3]


# --------------------------------------------------------------------------- #
# Remotion: validated Custom TSX is reused while its coder input is unchanged
# --------------------------------------------------------------------------- #
def _custom_blueprint(custom_indexes: tuple[int, ...]) -> RemotionBlueprint:
    data = fake_remotion_blueprint("x", "cs", 240).model_dump()
    for index in custom_indexes:
        data["scenes"][index]["component"] = "Custom"
        data["scenes"][index]["visual_intent"] = f"draw diagram number {index}"
    return RemotionBlueprint.model_validate(data)


def _remotion_engine() -> tuple[RemotionEngine, list[list[str]], MagicMock]:
    settings = Settings(
        repo_root=_REPO_ROOT,
        fake_llm=False,
        openai_api_key="test-key",
        scene_coder_enabled=True,
        scene_coder_smoke_render=False,
    )
    engine = RemotionEngine(settings, LLMClient(settings))
    waves: list[list[str]] = []

    def code_scenes(custom, blueprint, remotion_dir, public_dir):
        waves.append([scene.key for scene in custom])
        return {
            scene.key: f"export const {scene.key}: React.FC<any> = () => null; // {len(waves)}"
            for scene in custom
        }

    engine.scene_coder._code_scenes_in_waves = code_scenes
    materializer = MagicMock()
    engine.materializer = materializer
    return engine, waves, materializer


def test_remotion_engine_reuses_tsx_for_unchanged_custom_scenes(tmp_path: Path) -> None:
    engine, waves, materializer = _remotion_engine()
    blueprint = _custom_blueprint((1, 2))
    keys = [blueprint.scenes[1].key, blueprint.scenes[2].key]

    engine.generate_scenes(blueprint, tmp_path)
    assert sorted(waves[-1]) == sorted(keys)
    first_codes = materializer.write_scene_codes.call_args.args[2]

    # A repair that rewrites scene 2 only: scene 1 keeps its validated code.
    blueprint.scenes[2].visual_intent = "draw a different diagram"
    engine.generate_scenes(blueprint, tmp_path)
    assert waves[-1] == [keys[1]]
    codes = materializer.write_scene_codes.call_args.args[2]
    assert set(codes) == set(keys)
    assert codes[keys[0]] == first_codes[keys[0]]

    # Nothing changed: no LLM wave at all.
    calls = len(waves)
    engine.generate_scenes(blueprint, tmp_path)
    assert len(waves) == calls

    engine.forget_scene_codes({keys[0]})
    engine.generate_scenes(blueprint, tmp_path)
    assert waves[-1] == [keys[0]]

    engine.forget_scene_codes()
    engine.generate_scenes(blueprint, tmp_path)
    assert sorted(waves[-1]) == sorted(keys)


def test_remotion_scene_code_is_not_reused_after_fallback(tmp_path: Path, monkeypatch) -> None:
    engine, waves, _ = _remotion_engine()
    blueprint = _custom_blueprint((1,))
    key = blueprint.scenes[1].key
    monkeypatch.setattr(
        "video_api.pipeline.remotion_materialize.fallback_custom_to_palette",
        lambda *a, **k: None,
    )

    def failing(custom, *_):
        waves.append([scene.key for scene in custom])
        return {}

    engine.scene_coder._code_scenes_in_waves = failing
    engine.generate_scenes(blueprint, tmp_path)
    engine.generate_scenes(blueprint, tmp_path)
    assert waves == [[key], [key]]


# --------------------------------------------------------------------------- #
# Deferred TTS reporter: counts in the background, writes once activated
# --------------------------------------------------------------------------- #
def test_deferred_tts_reporter_writes_only_after_activate() -> None:
    session = MagicMock()
    job = SimpleNamespace(id="j", substep_unit=None, substep_current=None, substep_total=None)
    reporter = TTSSegmentReporter(session, job, total_segments=4, deferred=True)

    reporter("stdout", "Generating Kokoro segment Scene1EN")
    reporter("stdout", "Generating Kokoro segment Scene2EN")
    session.commit.assert_not_called()

    reporter.activate()
    assert (job.substep_unit, job.substep_current, job.substep_total) == ("segments", 2, 4)
    reporter("stdout", "Generating Kokoro segment Scene3EN")
    assert job.substep_current == 3
    assert session.commit.call_count == 2


# --------------------------------------------------------------------------- #
# Pipeline: voice starts right after materialization
# --------------------------------------------------------------------------- #
class _VoiceRunner:
    """Voice command (["voice"]) runs on its own schedule; other commands record."""

    def __init__(self, voice_delay: float = 0.0, voice_error: Exception | None = None) -> None:
        self.calls: list[str] = []
        self.voice_started = threading.Event()
        self.voice_finished = threading.Event()
        self.voice_delay = voice_delay
        self.voice_error = voice_error

    def run(self, args: list[str], cwd: Path, log_name: str, env: Any = None, on_line: Any = None):
        self.calls.append(log_name)
        if args == ["voice"]:
            self.voice_started.set()
            time.sleep(self.voice_delay)
            self.voice_finished.set()
            if self.voice_error is not None:
                raise self.voice_error
        return CompletedProcess(args, 0, stdout="", stderr="")


def _overlap_pipeline(tmp_path: Path, monkeypatch, job_id: str, overlap: bool, max_repairs: int = 0):
    import video_api.pipeline.production as production

    pipeline, _, job_id, _ = _pipeline(
        tmp_path, monkeypatch, review_passes=True, max_repairs=max_repairs, job_id=job_id
    )
    # A repair attempt re-plans through repair_blueprint; hand it back the same
    # real blueprint so the second attempt runs on serialisable data.
    pipeline.engine.repair_blueprint.return_value = pipeline.engine.generate_blueprint.return_value
    pipeline.settings = dataclasses.replace(pipeline.settings, voice_codegen_overlap=overlap)
    monkeypatch.setattr(production, "voice_command_for_settings", lambda s: (["voice"], None))
    workspace = Path(pipeline.settings.jobs_root) / job_id
    workspace.mkdir(parents=True, exist_ok=True)
    return pipeline, job_id, workspace


def test_voice_runs_during_scene_codegen(tmp_path: Path, monkeypatch) -> None:
    pipeline, job_id, workspace = _overlap_pipeline(tmp_path, monkeypatch, "job-voice-overlap", True)
    runner = _VoiceRunner(voice_delay=0.05)
    seen_during_codegen: list[bool] = []

    def generate_scenes(*_a, **_k):
        seen_during_codegen.append(runner.voice_started.wait(timeout=5))

    pipeline.engine.generate_scenes.side_effect = generate_scenes

    with SessionLocal() as session:
        job = session.get(VideoJob, job_id)
        pipeline._run_with_repairs(session, job, workspace, runner, workspace / "reports")
        assert job.status == "completed"

    assert seen_during_codegen == [True]
    assert runner.calls.count("voice.log") == 1
    assert runner.calls.index("voice.log") < runner.calls.index("render-final.log")
    report = json.loads((workspace / "reports" / "report.json").read_text(encoding="utf-8"))
    assert report["voice"]["overlap"] == "scene_codegen"
    assert report["voice"]["seconds"] >= report["voice"]["wait_seconds"] >= 0


def test_voice_after_codegen_when_overlap_disabled(tmp_path: Path, monkeypatch) -> None:
    pipeline, job_id, workspace = _overlap_pipeline(tmp_path, monkeypatch, "job-voice-serial", False)
    runner = _VoiceRunner()
    started_during_codegen: list[bool] = []
    pipeline.engine.generate_scenes.side_effect = lambda *a, **k: started_during_codegen.append(
        runner.voice_started.is_set()
    )

    with SessionLocal() as session:
        job = session.get(VideoJob, job_id)
        pipeline._run_with_repairs(session, job, workspace, runner, workspace / "reports")

    assert started_during_codegen == [False]
    report = json.loads((workspace / "reports" / "report.json").read_text(encoding="utf-8"))
    assert report["voice"]["overlap"] == "off"


def test_background_voice_error_fails_at_voice_step(tmp_path: Path, monkeypatch) -> None:
    pipeline, job_id, workspace = _overlap_pipeline(tmp_path, monkeypatch, "job-voice-error", True)
    runner = _VoiceRunner(voice_error=RuntimeError("remote TTS unavailable"))

    with SessionLocal() as session:
        job = session.get(VideoJob, job_id)
        with pytest.raises(RuntimeError, match="remote TTS unavailable"):
            pipeline._run_with_repairs(session, job, workspace, runner, workspace / "reports")
        assert job.current_step == "voice_generation"
    assert "render-final.log" not in runner.calls


def test_codegen_failure_waits_for_background_voice(tmp_path: Path, monkeypatch) -> None:
    pipeline, job_id, workspace = _overlap_pipeline(tmp_path, monkeypatch, "job-voice-wait", True)
    runner = _VoiceRunner(voice_delay=0.2)

    def generate_scenes(*_a, **_k):
        runner.voice_started.wait(timeout=5)
        raise ValueError("static validation failed")

    pipeline.engine.generate_scenes.side_effect = generate_scenes

    with SessionLocal() as session:
        job = session.get(VideoJob, job_id)
        with pytest.raises(ValueError, match="static validation failed"):
            pipeline._run_with_repairs(session, job, workspace, runner, workspace / "reports")
    assert runner.voice_finished.is_set()


def test_codegen_failure_records_how_long_the_voice_drain_cost(
    tmp_path: Path, monkeypatch
) -> None:
    """Waiting for the background voice before repairing is a latency cost we
    chose to pay; it has to be measurable before anyone argues for killing the
    process instead."""
    pipeline, job_id, workspace = _overlap_pipeline(
        tmp_path, monkeypatch, "job-voice-drain", True, max_repairs=1
    )
    runner = _VoiceRunner(voice_delay=0.2)
    attempts: list[int] = []

    def generate_scenes(*_a, **_k):
        attempts.append(len(attempts))
        if len(attempts) == 1:
            runner.voice_started.wait(timeout=5)
            raise ValueError("static validation failed")

    pipeline.engine.generate_scenes.side_effect = generate_scenes

    with SessionLocal() as session:
        job = session.get(VideoJob, job_id)
        pipeline._run_with_repairs(session, job, workspace, runner, workspace / "reports")
        assert job.status == "completed"

    report = (workspace / "attempt_0_error.txt").read_text(encoding="utf-8")
    assert "repair_voice_drain_seconds=" in report
    drained = float(report.rsplit("repair_voice_drain_seconds=", 1)[1].strip())
    assert drained >= 0.0
    # The measurement belongs to the failing attempt only.
    assert not (workspace / "attempt_1_error.txt").exists()


def test_cancel_does_not_wait_for_the_background_voice(tmp_path: Path, monkeypatch) -> None:
    """No repair follows a cancel, so draining would just hold the worker slot for
    the whole TTS run while the job is already terminal."""
    pipeline, job_id, workspace = _overlap_pipeline(tmp_path, monkeypatch, "job-voice-cancel", True)
    runner = _VoiceRunner(voice_delay=30.0)

    def generate_scenes(*_a, **_k):
        runner.voice_started.wait(timeout=5)
        raise JobCancelled()

    pipeline.engine.generate_scenes.side_effect = generate_scenes

    with SessionLocal() as session:
        job = session.get(VideoJob, job_id)
        started = time.monotonic()
        with pytest.raises(JobCancelled):
            pipeline._run_with_repairs(session, job, workspace, runner, workspace / "reports")
        elapsed = time.monotonic() - started

    assert elapsed < 5.0
    assert not runner.voice_finished.is_set()
    assert not (workspace / "attempt_0_error.txt").exists()


class _FakeSpeculative:
    def __init__(self) -> None:
        self.stopped: list[bool] = []

    def stop(self, abort: bool = False) -> dict:
        self.stopped.append(abort)
        return {"rendered_seconds": {}, "already_cached": [], "failed": {}, "skipped": {}}


def test_voice_failure_stops_the_speculative_render(tmp_path: Path, monkeypatch) -> None:
    """A dead voice must not leave Manim processes rendering scenes nobody will
    use (and the job fails at the voice step, not at the render)."""
    pipeline, job_id, workspace = _overlap_pipeline(tmp_path, monkeypatch, "job-voice-spec", True)
    pipeline.settings = dataclasses.replace(pipeline.settings, voice_render_overlap=True)
    runner = _VoiceRunner(voice_delay=0.2, voice_error=RuntimeError("remote TTS unavailable"))
    speculative = _FakeSpeculative()
    monkeypatch.setattr(pipeline, "_start_speculative_render", lambda *a, **k: speculative)

    with SessionLocal() as session:
        job = session.get(VideoJob, job_id)
        with pytest.raises(RuntimeError, match="remote TTS unavailable"):
            pipeline._run_with_repairs(session, job, workspace, runner, workspace / "reports")

    assert speculative.stopped == [True]
    assert "render-final.log" not in runner.calls


def test_voice_failure_does_not_invalidate_any_scene_code(tmp_path: Path, monkeypatch) -> None:
    """A transient TTS failure must not re-code every scene: that would also
    change every render cache key."""
    pipeline, job_id, workspace = _overlap_pipeline(
        tmp_path, monkeypatch, "job-voice-forget", True, max_repairs=1
    )
    runner = _VoiceRunner(voice_error=RuntimeError("remote TTS unavailable"))
    forgotten: list = []
    pipeline.engine.forget_scene_codes.side_effect = forgotten.append

    with SessionLocal() as session:
        job = session.get(VideoJob, job_id)
        with pytest.raises(RuntimeError, match="remote TTS unavailable"):
            pipeline._run_with_repairs(session, job, workspace, runner, workspace / "reports")

    assert forgotten == []


def _voice_command_failure(workspace: Path, last_line: str) -> CommandExecutionError:
    tail = f"Traceback (most recent call last):\n  ...\n{last_line}\n"
    return CommandExecutionError(["voice"], "voice.log", workspace / "logs" / "voice.log", tail)


_SERVER_FAILURES = {
    "unreachable": (
        "TTS server unreachable at http://tts:8100/v1/tts/batch: [Errno 111] Connection refused"
    ),
    "mismatch": (
        "TTS server returned HTTP 409 for http://tts:8100/v1/tts/batch: "
        "{\"detail\":\"this server runs 'OpenMOSS-Team/MOSS-TTS-v1.5' (TTS_SERVER_ENGINE=moss)\"}"
    ),
    "restart": "TTS server job 3f2a failed: interrupted by server restart",
}


@pytest.mark.parametrize("overlap", [True, False], ids=["overlap", "serial"])
@pytest.mark.parametrize("kind", sorted(_SERVER_FAILURES))
def test_tts_server_failure_fails_the_job_without_any_repair(
    tmp_path: Path, monkeypatch, kind: str, overlap: bool
) -> None:
    """Rewriting the narration cannot bring a TTS server back: no LLM repair,
    and the server's own message is the job error."""
    pipeline, job_id, workspace = _overlap_pipeline(
        tmp_path, monkeypatch, f"job-voice-infra-{kind}-{overlap}", overlap, max_repairs=2
    )
    message = _SERVER_FAILURES[kind]
    runner = _VoiceRunner(
        voice_error=_voice_command_failure(workspace, f"{TTS_SERVER_ERROR_MARKER} {message}")
    )

    with SessionLocal() as session:
        job = session.get(VideoJob, job_id)
        with pytest.raises(VoiceInfrastructureError) as raised:
            pipeline._run_with_repairs(session, job, workspace, runner, workspace / "reports")
        assert job.current_step == "voice_generation"

    assert str(raised.value).startswith(message)
    pipeline.engine.repair_blueprint.assert_not_called()
    assert runner.calls.count("voice.log") == 1
    assert not (workspace / "attempt_0_error.txt").exists()


def test_a_voice_failure_a_rewrite_can_fix_still_goes_to_repair(
    tmp_path: Path, monkeypatch
) -> None:
    # HTTP 413 (a segment too long) carries no marker: a shorter narration fixes it.
    pipeline, job_id, workspace = _overlap_pipeline(
        tmp_path, monkeypatch, "job-voice-413", False, max_repairs=1
    )
    runner = _VoiceRunner(
        voice_error=_voice_command_failure(
            workspace,
            "RuntimeError: TTS server returned HTTP 413 for http://tts:8100/v1/tts/batch: "
            "{\"detail\":\"segment 'Scene3' exceeds 2000 characters\"}",
        )
    )

    with SessionLocal() as session:
        job = session.get(VideoJob, job_id)
        with pytest.raises(CommandExecutionError):
            pipeline._run_with_repairs(session, job, workspace, runner, workspace / "reports")

    assert pipeline.engine.repair_blueprint.call_count == 1
    assert runner.calls.count("voice.log") == 2


def test_rejected_llm_credentials_fail_the_job_without_any_repair(tmp_path: Path, monkeypatch) -> None:
    """A 401/403/404 from the provider cannot be repaired: no repair_blueprint
    call, and the job error tells the user what to check."""
    from video_api.pipeline.llm import LLMConfigurationError

    pipeline, job_id, workspace = _overlap_pipeline(
        tmp_path, monkeypatch, "job-llm-401", False, max_repairs=2
    )
    pipeline.engine.generate_blueprint.side_effect = LLMConfigurationError(
        "The LLM provider refused the request (HTTP 401: API key expired). Check OPENAI_API_KEY"
    )
    with SessionLocal() as session:
        job = session.get(VideoJob, job_id)
        with pytest.raises(LLMConfigurationError, match="OPENAI_API_KEY"):
            pipeline._run_with_repairs(session, job, workspace, _VoiceRunner(), workspace / "reports")
    pipeline.engine.repair_blueprint.assert_not_called()
    assert not (workspace / "attempt_0_error.txt").exists()


def test_failed_translation_on_a_secondary_job_never_plans(tmp_path: Path, monkeypatch) -> None:
    """Every attempt of a secondary batch job translates the master again; a
    persistent failure fails the job without any planning or repair call."""
    pipeline, job_id, workspace = _overlap_pipeline(
        tmp_path, monkeypatch, "job-translate-fails", False, max_repairs=2
    )
    master = pipeline.engine.generate_blueprint.return_value.model_dump()
    monkeypatch.setattr(pipeline, "_load_master_blueprint", lambda _s, _j: master)
    pipeline.engine.translate_blueprint.side_effect = ValueError(
        "translation into fr of scenes Scene1_HookEN..Scene6_RecapEN failed after 2 attempts"
    )
    with SessionLocal() as session:
        job = session.get(VideoJob, job_id)
        with pytest.raises(ValueError, match="translation into fr"):
            pipeline._run_with_repairs(session, job, workspace, _VoiceRunner(), workspace / "reports")
    assert pipeline.engine.translate_blueprint.call_count == 3
    pipeline.engine.generate_blueprint.assert_not_called()
    pipeline.engine.repair_blueprint.assert_not_called()
