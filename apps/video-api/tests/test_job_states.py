"""Job lifecycle edge cases: reaper, cancel, relaunch, enqueue failure, purge,
artifact confinement, retention download, LLM-key guard."""
from __future__ import annotations

import dataclasses
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

import video_api.main as main_module
from video_api.db import SessionLocal, init_db, reap_stale_jobs
from video_api.models import VideoJob

OLD = datetime.now(timezone.utc) - timedelta(hours=48)


class _Task:
    def __init__(self, fail: bool = False) -> None:
        self.fail = fail

    def delay(self, job_id: str):
        if self.fail:
            raise ConnectionError("redis down")
        return type("R", (), {"id": "task-1"})()


@pytest.fixture()
def client(monkeypatch):
    init_db()
    with SessionLocal() as session:
        session.query(VideoJob).delete()
        session.commit()
    monkeypatch.setattr(main_module, "run_video_job", _Task())
    with TestClient(main_module.app) as test_client:
        yield test_client


def _row(job_id: str, status: str, tmp_path: Path, **extra) -> Path:
    workspace = tmp_path / job_id
    workspace.mkdir(parents=True, exist_ok=True)
    with SessionLocal() as session:
        session.add(
            VideoJob(
                id=job_id, prompt="p", status=status, artifact_dir=str(workspace),
                created_at=OLD, updated_at=OLD, **extra,
            )
        )
        session.commit()
    return workspace


def _status(job_id: str) -> str:
    with SessionLocal() as session:
        return session.get(VideoJob, job_id).status


@pytest.mark.parametrize("status", ["completed", "cancelled", "failed_render", "failed_generation", "failed_stale"])
def test_reaper_leaves_terminal_jobs_alone(client, tmp_path, status) -> None:
    _row("j1", status, tmp_path)
    assert reap_stale_jobs(20) == 0
    assert _status("j1") == status


def test_reaper_fails_stalled_active_job(client, tmp_path) -> None:
    _row("j1", "rendering", tmp_path)
    assert reap_stale_jobs(20) == 1
    assert _status("j1") == "failed_stale"


def test_cancel_active_job(client, tmp_path) -> None:
    _row("j1", "rendering", tmp_path)
    response = client.delete("/v1/videos/j1")
    assert response.status_code == 200
    assert response.json()["status"] == "cancelled"
    assert _status("j1") == "cancelled"


def test_relaunch_failed_job(client, tmp_path) -> None:
    _row("j1", "failed_render", tmp_path)
    response = client.post("/v1/videos/j1/relaunch")
    assert response.status_code == 202
    new_id = response.json()["job_id"]
    assert new_id != "j1"
    assert _status(new_id) == "queued"
    assert _status("j1") == "failed_render"


def test_enqueue_failure_marks_job_failed_and_returns_503(client, monkeypatch) -> None:
    monkeypatch.setattr(main_module, "run_video_job", _Task(fail=True))
    response = client.post("/v1/videos", json={"prompt": "Explain how page tables work in detail"})
    assert response.status_code == 503
    with SessionLocal() as session:
        (job,) = session.query(VideoJob).all()
    assert job.status == "failed_generation"
    assert "broker" in job.error_message


def test_enqueue_failure_fails_whole_batch(client, monkeypatch) -> None:
    monkeypatch.setattr(main_module, "run_video_job", _Task(fail=True))
    response = client.post(
        "/v1/videos", json={"prompt": "Explain how page tables work in detail", "languages": ["en", "fr"]}
    )
    assert response.status_code == 503
    with SessionLocal() as session:
        assert {j.status for j in session.query(VideoJob).all()} == {"failed_generation"}


def test_cancelling_queued_primary_releases_secondaries(client, tmp_path) -> None:
    _row("p", "queued", tmp_path, batch_id="b", is_primary=True, current_step="queued")
    _row("s", "queued", tmp_path, batch_id="b", is_primary=False, current_step="waiting_for_master")
    assert client.delete("/v1/videos/p").status_code == 200
    assert _status("s") == "failed_generation"


def test_purge_of_active_job_is_refused(client, tmp_path) -> None:
    workspace = _row("j1", "rendering", tmp_path)
    response = client.delete("/v1/videos/j1?purge=true")
    assert response.status_code == 409
    assert "cancel" in response.json()["detail"]
    assert _status("j1") == "rendering"
    assert workspace.exists()


def test_artifact_is_confined_to_the_job_directory(client, tmp_path) -> None:
    _row("j1", "completed", tmp_path)
    other = _row("j2", "completed", tmp_path)
    (other / "final.mp4").write_bytes(b"x")
    (tmp_path / "j1" / "ok.txt").write_text("ok")
    with SessionLocal() as session:
        for hostile in ("../j2/final.mp4", "../../etc/passwd", "/etc/passwd"):
            with pytest.raises(HTTPException) as exc:
                main_module.get_artifact("j1", hostile, session)
            assert exc.value.status_code == 404
        assert main_module.get_artifact("j1", "ok.txt", session).path.name == "ok.txt"


def test_download_after_retention_purge_is_410(client, tmp_path) -> None:
    _row("j1", "completed", tmp_path, final_video_path=None)
    assert client.get("/v1/videos/j1").json()["download_url"] is None
    response = client.get("/v1/videos/j1/download")
    assert response.status_code == 410
    assert "purged" in response.json()["detail"]


def test_download_link_announced_only_when_file_exists(client, tmp_path) -> None:
    workspace = _row("j1", "completed", tmp_path, final_video_path=str(tmp_path / "j1" / "final.mp4"))
    assert client.get("/v1/videos/j1").json()["download_url"] is None
    (workspace / "final.mp4").write_bytes(b"x")
    assert client.get("/v1/videos/j1").json()["download_url"] == "/v1/videos/j1/download"


@pytest.mark.parametrize("key", [None, "", "  "])
def test_job_creation_refused_with_empty_llm_key(client, monkeypatch, key) -> None:
    monkeypatch.setattr(main_module, "settings", dataclasses.replace(main_module.settings, fake_llm=False, openai_api_key=key))
    response = client.post("/v1/videos", json={"prompt": "Explain how page tables work in detail"})
    assert response.status_code == 503
    assert "OPENAI_API_KEY" in response.json()["detail"]


def test_placeholder_key_refused_only_for_the_official_api(client, monkeypatch, tmp_path) -> None:
    body = {"prompt": "Explain how page tables work in detail"}
    base = dataclasses.replace(main_module.settings, fake_llm=False, openai_api_key="change-me", openai_base_url=None)
    monkeypatch.setattr(main_module, "settings", base)
    assert client.post("/v1/videos", json=body).status_code == 503
    _row("j1", "failed_render", tmp_path)
    assert client.post("/v1/videos/j1/relaunch").status_code == 503  # relaunch is guarded too
    local = dataclasses.replace(base, openai_base_url="http://host.docker.internal:8000/v1")
    monkeypatch.setattr(main_module, "settings", local)
    assert client.post("/v1/videos", json=body).status_code == 202


def test_job_creation_allowed_with_real_key_or_fake_llm(client, monkeypatch) -> None:
    body = {"prompt": "Explain how page tables work in detail"}
    monkeypatch.setattr(main_module, "settings", dataclasses.replace(main_module.settings, fake_llm=False, openai_api_key="sk-real"))
    assert client.post("/v1/videos", json=body).status_code == 202
    monkeypatch.setattr(main_module, "settings", dataclasses.replace(main_module.settings, fake_llm=True, openai_api_key=""))
    assert client.post("/v1/videos", json=body).status_code == 202


def test_worker_stops_and_cleans_up_when_its_row_is_purged(tmp_path, monkeypatch) -> None:
    import uuid

    from video_api.config import Settings
    from video_api.pipeline.production import VideoPipeline

    init_db()
    jobs_root = tmp_path / "jobs"
    job_id = str(uuid.uuid4())
    _row(job_id, "queued", jobs_root)
    # status must be active for run() to start; _row ages it, which is fine here.
    pipeline = VideoPipeline(Settings(fake_llm=True, jobs_root=jobs_root))

    def purge_then_update(session, job, workspace):
        with SessionLocal() as other:
            other.delete(other.get(VideoJob, job_id))
            other.commit()
        pipeline._update(session, job, "planning", 5, "planning")

    import video_api.pipeline.production as production_module

    monkeypatch.setattr(production_module, "apply_job_voice", lambda settings, voice: settings)
    monkeypatch.setattr(pipeline, "_prepare_research", purge_then_update)
    assert pipeline.run(job_id) == "cancelled"
    assert not (jobs_root / job_id).exists()


def test_worker_skips_a_job_that_is_already_terminal(tmp_path) -> None:
    from video_api.config import Settings
    from video_api.pipeline.production import VideoPipeline

    init_db()
    for status in ("cancelled", "failed_generation", "completed"):
        job_id = f"term-{status}"
        _row(job_id, status, tmp_path / "jobs")
        pipeline = VideoPipeline(Settings(fake_llm=True, jobs_root=tmp_path / "jobs"))
        assert pipeline.run(job_id) == status
        assert _status(job_id) == status


def test_fan_out_enqueue_failure_marks_secondaries_failed(client, tmp_path, monkeypatch) -> None:
    import video_api.tasks as tasks_module

    _row("p", "completed", tmp_path, batch_id="b", is_primary=True, current_step="done")
    _row("s", "queued", tmp_path, batch_id="b", is_primary=False, current_step="waiting_for_master")
    monkeypatch.setattr(tasks_module, "run_video_job", _Task(fail=True))
    tasks_module._fan_out_batch("p")
    assert _status("s") == "failed_generation"


def test_status_reports_the_default_engine_when_request_omits_it(client, monkeypatch) -> None:
    body = {"prompt": "Explain how page tables work in detail"}
    for default, expected in (("manim", "manim"), ("remotion", "remotion"), ("", "remotion")):
        monkeypatch.setattr(main_module, "settings", dataclasses.replace(main_module.settings, render_engine=default))
        job_id = client.post("/v1/videos", json=body).json()["job_id"]
        assert client.get(f"/v1/videos/{job_id}").json()["render_engine"] == expected
        listed = {j["job_id"]: j for j in client.get("/v1/videos").json()["jobs"]}
        assert listed[job_id]["render_engine"] == expected


def test_old_job_without_engine_still_answers(client, tmp_path) -> None:
    _row("old", "completed", tmp_path, production_config="{}")
    assert client.get("/v1/videos/old").json()["render_engine"] is None
