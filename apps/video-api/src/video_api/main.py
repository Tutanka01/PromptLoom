from __future__ import annotations

import json
import logging
from contextlib import asynccontextmanager
from pathlib import Path
from uuid import uuid4

from fastapi import Depends, FastAPI, File, Header, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from sqlalchemy import text

from sqlalchemy.orm import Session

from video_api.config import get_settings
from video_api.db import SessionLocal, gc_job_workspaces, get_session, init_db, reap_stale_jobs
from video_api.documents import Document, DocumentError, DocumentNotFound, DocumentStore, gc_documents
from video_api.logging_setup import configure_logging
from video_api.models import VideoJob, is_terminal as _is_terminal
from video_api.capabilities import capabilities_payload, unsupported_languages_error
from video_api.schemas import (
    BatchJobRef,
    BatchStatusResponse,
    CapabilitiesResponse,
    DocumentFigureInfo,
    DocumentResponse,
    DocumentSectionInfo,
    SubstepProgress,
    VideoCreateRequest,
    VideoCreateResponse,
    VideoStatusResponse,
    VoicesResponse,
)
from video_api.event_bus import channel_for, snapshot_of
from video_api.storage import ensure_within, job_root
from video_api.tasks import _abort_batch_secondaries, run_video_job
from video_api.voices import VoiceSelectionError, resolve_voice, voices_payload


settings = get_settings()
configure_logging(settings.log_level)
logger = logging.getLogger(__name__)

def _require_llm_configured() -> None:
    """Refuse jobs that can only fail on a missing/placeholder LLM key.

    llm.py already raises on an empty key before any request, so that is
    blocked here for a readable message. `change-me` (the .env.example value)
    only fails against the official OpenAI API: a custom OPENAI_BASE_URL is
    typically a local server that ignores the key, so it stays allowed.
    """
    if settings.fake_llm:
        return
    key = (settings.openai_api_key or "").strip()
    if key == "" or (key == "change-me" and not (settings.openai_base_url or "").strip()):
        raise HTTPException(
            status_code=503,
            detail="LLM not configured: set OPENAI_API_KEY to a real key (or VIDEO_API_FAKE_LLM=1 for a dry run)",
        )


def _production_config(request: VideoCreateRequest) -> dict:
    """Production options with the engine resolved now (same rule as the worker:
    request, else server default, else remotion) so status can report what ran."""
    config = request.production_options().model_dump()
    if not config.get("render_engine"):
        default = (settings.render_engine or "").strip().lower()
        config["render_engine"] = default if default in ("manim", "remotion") else "remotion"
    return config


def _enqueue(job_id: str, session: Session, *jobs_to_fail: VideoJob) -> str:
    """Send the job to the broker; on failure mark rows failed and answer 503
    instead of leaving ghost `queued` rows no worker will ever pick up."""
    try:
        return run_video_job.delay(job_id).id
    except Exception as exc:
        logger.exception("api.job.enqueue_failed job_id=%s", job_id)
        for job in jobs_to_fail:
            job.status = "failed_generation"
            job.error_message = f"could not enqueue job: task broker unavailable ({type(exc).__name__})"
            session.add(job)
        session.commit()
        raise HTTPException(status_code=503, detail="task broker unavailable; job was not queued") from exc


def _safe_path(path: Path, root: Path) -> Path:
    try:
        return ensure_within(path, root)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail="artifact not found") from exc


@asynccontextmanager
async def lifespan(_: FastAPI):
    logger.info("api.startup app=%s jobs_root=%s", settings.app_name, settings.jobs_root)
    init_db(max_attempts=30, delay_seconds=2.0)
    settings.jobs_root.mkdir(parents=True, exist_ok=True)
    settings.documents_root.mkdir(parents=True, exist_ok=True)
    reaped = reap_stale_jobs(settings.stale_job_reap_hours)
    if reaped:
        logger.warning("api.startup.reaped_stale_jobs count=%d", reaped)
    if settings.job_ttl_days > 0:
        collected = gc_job_workspaces(settings.jobs_root, settings.job_ttl_days)
        if collected:
            logger.info("api.startup.gc_job_workspaces count=%d", collected)
        removed = gc_documents(settings.documents_root, settings.job_ttl_days)
        if removed:
            logger.info("api.startup.gc_documents count=%d", removed)
    logger.info("api.ready")
    yield
    logger.info("api.shutdown")


def require_api_key(x_api_key: str | None = Header(default=None)) -> None:
    """Optional auth: enforced only when VIDEO_API_KEYS is configured."""
    if settings.api_keys and x_api_key not in settings.api_keys:
        raise HTTPException(status_code=401, detail="invalid or missing API key")


def require_api_key_or_query(
    x_api_key: str | None = Header(default=None),
    api_key: str | None = Query(default=None),
) -> None:
    """Same as ``require_api_key`` but also accepts the key via
    ``?api_key=<value>`` in the URL. Meant for endpoints consumed by
    ``EventSource`` — the browser API can't attach a custom header, so a
    query-string fallback is the standard way to authenticate SSE streams.
    Both entry points are equivalent; either matching value passes."""
    if not settings.api_keys:
        return
    if x_api_key in settings.api_keys or api_key in settings.api_keys:
        return
    raise HTTPException(status_code=401, detail="invalid or missing API key")


app = FastAPI(title=settings.app_name, version="0.2.0", lifespan=lifespan)


def _status_response(job: VideoJob) -> VideoStatusResponse:
    # Retention deletes the file but leaves the row `completed`: only announce a link that works.
    has_video = job.status == "completed" and job.final_video_path and Path(job.final_video_path).exists()
    download_url = f"/v1/videos/{job.id}/download" if has_video else None
    report_url = f"/v1/videos/{job.id}/report" if job.report_path else None
    try:
        production = json.loads(job.production_config or "{}")
    except (TypeError, ValueError):
        production = {}
    # A substep only surfaces when the pipeline populated the (unit, current,
    # total) triplet — clearing the columns at a status transition removes it
    # from the response.
    substep: SubstepProgress | None = None
    if job.substep_unit and job.substep_current is not None and job.substep_total is not None:
        substep = SubstepProgress(
            unit=job.substep_unit,
            current=job.substep_current,
            total=job.substep_total,
            eta_seconds=job.substep_eta_seconds,
        )
    return VideoStatusResponse(
        job_id=job.id,
        status=job.status,
        language=job.language,
        batch_id=job.batch_id,
        progress=job.progress,
        current_step=job.current_step,
        error_message=job.error_message,
        download_url=download_url,
        report_url=report_url,
        quality_profile=job.quality_profile,
        render_engine=production.get("render_engine"),
        production_mode=production.get("mode"),
        # Jobs created before the field existed ran with the LLM's free choice.
        art_direction=production.get("art_direction", "auto") if production else None,
        attempt_number=job.attempt_number,
        max_attempts=job.max_attempts,
        last_repair_reason=job.last_repair_reason,
        substep=substep,
    )


@app.get("/healthz")
def healthz() -> JSONResponse:
    checks: dict[str, str] = {}
    healthy = True
    try:
        with SessionLocal() as session:
            session.execute(text("SELECT 1"))
        checks["database"] = "ok"
    except Exception as exc:
        checks["database"] = f"error: {type(exc).__name__}"
        healthy = False
    try:
        import redis as redis_lib

        redis_lib.Redis.from_url(
            settings.redis_url, socket_connect_timeout=2, socket_timeout=2
        ).ping()
        checks["redis"] = "ok"
    except Exception as exc:
        checks["redis"] = f"error: {type(exc).__name__}"
        healthy = False
    return JSONResponse(
        status_code=200 if healthy else 503,
        content={"status": "ok" if healthy else "degraded", "checks": checks},
    )


@app.get(
    "/v1/capabilities",
    response_model=CapabilitiesResponse,
    dependencies=[Depends(require_api_key)],
)
def get_capabilities() -> CapabilitiesResponse:
    """Effective deployment state: which languages the configured TTS engine
    can speak per quality profile, which optional features (research, stock
    media, visual review) are actually configured, plus request limits and
    defaults. Clients should drive their forms from this instead of hardcoding
    what the server may or may not support."""
    return CapabilitiesResponse(**capabilities_payload(settings))


@app.get(
    "/v1/voices",
    response_model=VoicesResponse,
    dependencies=[Depends(require_api_key)],
)
def list_available_voices() -> VoicesResponse:
    """Selectable narration voices for the deployed TTS engine(s).

    Clients should pick from here before POSTing a `voice`: the effective
    engine depends on the quality profile (draft forces Kokoro), and MOSS
    voices are reference WAVs of the server-side voice bank.
    """
    return VoicesResponse(**voices_payload(settings))


@app.post(
    "/v1/videos",
    response_model=VideoCreateResponse,
    status_code=202,
    dependencies=[Depends(require_api_key)],
)
def create_video(request: VideoCreateRequest, session: Session = Depends(get_session)) -> VideoCreateResponse:
    languages = request.resolved_languages()
    if request.document_id and not DocumentStore(settings.documents_root).exists(request.document_id):
        raise HTTPException(
            status_code=422,
            detail=f"unknown document_id {request.document_id}: upload the PDF with POST /v1/documents first",
        )
    _require_llm_configured()
    language_error = unsupported_languages_error(settings, request.quality_profile, languages)
    if language_error:
        raise HTTPException(status_code=422, detail=language_error)
    if request.voice:
        try:
            resolve_voice(settings, request.quality_profile, request.voice, languages)
        except VoiceSelectionError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
    if len(languages) > 1:
        return _create_batch(request, languages, session)

    job_id = str(uuid4())
    artifact_dir = str(job_root(settings.jobs_root, job_id))
    logger.info(
        "api.job.create_requested job_id=%s language=%s theme=%s profile=%s prompt_chars=%d artifact_dir=%s",
        job_id,
        languages[0],
        request.theme,
        request.quality_profile,
        len(request.prompt),
        artifact_dir,
    )
    production_config = _production_config(request)
    job = VideoJob(
        id=job_id,
        prompt=request.prompt,
        theme=request.theme,
        language=languages[0],
        target_duration_seconds=request.target_duration_seconds,
        quality_profile=request.quality_profile,
        production_config=json.dumps(production_config),
        callback_url=request.callback_url,
        status="queued",
        progress=0,
        current_step="queued",
        artifact_dir=artifact_dir,
    )
    session.add(job)
    session.commit()
    task_id = _enqueue(job_id, session, job)
    job.celery_task_id = task_id
    session.commit()
    logger.info("api.job.enqueued job_id=%s task_id=%s status_url=/v1/videos/%s", job_id, task_id, job_id)
    return VideoCreateResponse(job_id=job_id, status_url=f"/v1/videos/{job_id}")


def _document_response(document: Document) -> DocumentResponse:
    return DocumentResponse(
        document_id=document.id,
        filename=document.filename,
        title=document.title,
        page_count=document.page_count,
        pages_analyzed=document.pages_analyzed,
        char_count=document.char_count,
        abstract=document.abstract[:1500],
        sections=[
            DocumentSectionInfo(id=s.id, heading=s.heading, page=s.page, chars=len(s.text))
            for s in document.sections
        ],
        figures=[
            DocumentFigureInfo(
                id=f.id,
                label=f.label,
                caption=f.caption,
                page=f.page,
                width=f.width,
                height=f.height,
                regions=[r.label for r in f.regions],
                image_url=f"/v1/documents/{document.id}/figures/{f.id}",
            )
            for f in document.figures
        ],
        warnings=document.warnings,
        created_at=document.created_at,
    )


@app.post(
    "/v1/documents",
    response_model=DocumentResponse,
    status_code=201,
    dependencies=[Depends(require_api_key)],
)
def upload_document(file: UploadFile = File(...)) -> DocumentResponse:
    """Upload a PDF to explain. Extraction (text sections + figures) runs
    now, so the response already lists what a video can use. Idempotent: the
    same bytes always map to the same document_id."""
    limit = settings.document_max_mb * 1024 * 1024
    data = file.file.read(limit + 1)
    if len(data) > limit:
        raise HTTPException(status_code=413, detail=f"document exceeds {settings.document_max_mb} MB")
    if b"%PDF-" not in data[:1024]:
        raise HTTPException(status_code=415, detail="only PDF documents are supported")
    try:
        document = DocumentStore(settings.documents_root).ingest(
            data, file.filename or "document.pdf", max_pages=settings.document_max_pages
        )
    except DocumentError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    logger.info(
        "api.document.ingested document_id=%s pages=%d sections=%d figures=%d chars=%d",
        document.id,
        document.page_count,
        len(document.sections),
        len(document.figures),
        document.char_count,
    )
    return _document_response(document)


@app.get("/v1/documents/{document_id}", response_model=DocumentResponse, dependencies=[Depends(require_api_key)])
def get_document(document_id: str) -> DocumentResponse:
    try:
        return _document_response(DocumentStore(settings.documents_root).load(document_id))
    except DocumentNotFound as exc:
        raise HTTPException(status_code=404, detail="document not found") from exc


@app.get("/v1/documents/{document_id}/figures/{figure_id}", dependencies=[Depends(require_api_key)])
def get_document_figure(document_id: str, figure_id: str) -> FileResponse:
    try:
        path = DocumentStore(settings.documents_root).figure_file(document_id, figure_id)
    except DocumentNotFound as exc:
        raise HTTPException(status_code=404, detail="figure not found") from exc
    if not path.is_file():
        raise HTTPException(status_code=404, detail="figure not found")
    return FileResponse(path, media_type="image/png")


def _create_batch(
    request: VideoCreateRequest, languages: list[str], session: Session
) -> VideoCreateResponse:
    """Create one video per language from a single prompt. The primary language
    (first) generates the master blueprint and is enqueued immediately; the
    secondaries are persisted as queued and enqueued by the worker once the
    primary completes (they translate its master). See tasks.fan_out_batch."""
    batch_id = str(uuid4())
    logger.info(
        "api.batch.create_requested batch_id=%s languages=%s theme=%s profile=%s prompt_chars=%d",
        batch_id,
        ",".join(languages),
        request.theme,
        request.quality_profile,
        len(request.prompt),
    )
    refs: list[BatchJobRef] = []
    batch_jobs: list[VideoJob] = []
    primary_id: str | None = None
    for index, language in enumerate(languages):
        job_id = str(uuid4())
        is_primary = index == 0
        if is_primary:
            primary_id = job_id
        production_config = _production_config(request)
        job = VideoJob(
            id=job_id,
            prompt=request.prompt,
            theme=request.theme,
            language=language,
            batch_id=batch_id,
            is_primary=is_primary,
            target_duration_seconds=request.target_duration_seconds,
            quality_profile=request.quality_profile,
            production_config=json.dumps(production_config),
            callback_url=request.callback_url,
            status="queued",
            progress=0,
            current_step="queued" if is_primary else "waiting_for_master",
            artifact_dir=str(job_root(settings.jobs_root, job_id)),
        )
        session.add(job)
        batch_jobs.append(job)
        refs.append(
            BatchJobRef(
                job_id=job_id,
                language=language,
                is_primary=is_primary,
                status_url=f"/v1/videos/{job_id}",
            )
        )
    session.commit()

    # Only the primary runs now; secondaries are fanned out by the worker after
    # the master blueprint exists.
    assert primary_id is not None
    task_id = _enqueue(primary_id, session, *batch_jobs)
    primary = session.get(VideoJob, primary_id)
    if primary is not None:
        primary.celery_task_id = task_id
        session.commit()
    logger.info(
        "api.batch.enqueued batch_id=%s primary_job_id=%s task_id=%s secondaries=%d",
        batch_id,
        primary_id,
        task_id,
        len(languages) - 1,
    )
    return VideoCreateResponse(
        job_id=primary_id,
        status_url=f"/v1/videos/{primary_id}",
        batch_id=batch_id,
        jobs=refs,
    )


@app.get("/v1/videos", dependencies=[Depends(require_api_key)])
def list_videos(
    status: str | None = Query(default=None, max_length=40),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    session: Session = Depends(get_session),
) -> dict:
    query = session.query(VideoJob).order_by(VideoJob.created_at.desc())
    if status:
        query = query.filter(VideoJob.status == status)
    jobs = query.offset(offset).limit(limit).all()
    return {
        "jobs": [_status_response(job).model_dump() for job in jobs],
        "limit": limit,
        "offset": offset,
    }


@app.get(
    "/v1/batches/{batch_id}",
    response_model=BatchStatusResponse,
    dependencies=[Depends(require_api_key)],
)
def get_batch(batch_id: str, session: Session = Depends(get_session)) -> BatchStatusResponse:
    jobs = (
        session.query(VideoJob)
        .filter(VideoJob.batch_id == batch_id)
        .order_by(VideoJob.is_primary.desc(), VideoJob.created_at.asc())
        .all()
    )
    if not jobs:
        raise HTTPException(status_code=404, detail="batch not found")
    return BatchStatusResponse(
        batch_id=batch_id,
        languages=[job.language for job in jobs],
        jobs=[_status_response(job) for job in jobs],
    )


@app.get("/v1/videos/{job_id}", response_model=VideoStatusResponse, dependencies=[Depends(require_api_key)])
def get_video(job_id: str, session: Session = Depends(get_session)) -> VideoStatusResponse:
    job = session.get(VideoJob, job_id)
    if job is None:
        logger.warning("api.job.status_not_found job_id=%s", job_id)
        raise HTTPException(status_code=404, detail="job not found")
    logger.info(
        "api.job.status job_id=%s status=%s progress=%s step=%s",
        job.id,
        job.status,
        job.progress,
        job.current_step,
    )
    return _status_response(job)


_SSE_HEARTBEAT_SECONDS = 15.0
_SSE_POLL_TIMEOUT_SECONDS = 1.0


def _is_terminal_snapshot(payload: dict) -> bool:
    status = payload.get("status") or ""
    return _is_terminal(status)


@app.get(
    "/v1/videos/{job_id}/events",
    dependencies=[Depends(require_api_key_or_query)],
    response_class=StreamingResponse,
)
async def video_events(job_id: str) -> StreamingResponse:
    """Server-Sent Events stream for one job.

    Contract:

    * The first message is an `event: snapshot` carrying the current row
      state — clients that connect mid-job pick up immediately without an
      extra GET.
    * Every subsequent state change (status transition, attempt bump, sub-step
      tick — see ``event_bus.publish_job_snapshot``) becomes an
      `event: state`.
    * When the job reaches a terminal status the server emits a final
      `event: terminal` and closes.
    * A `: heartbeat` comment is sent every 15 seconds if nothing else moves,
      so proxies don't drop the connection and browsers don't reconnect.

    Failures (Redis outage, job vanished mid-stream) close the response with
    a best-effort `event: error`. Clients that lose the stream fall back to
    polling ``GET /v1/videos/{id}`` — the DB row is authoritative.
    """
    # Cheap existence check so 404 is fast (bad job id doesn't tie up a Redis
    # subscription). We don't hold the session open for the whole stream.
    with SessionLocal() as session:
        job = session.get(VideoJob, job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="job not found")
        initial_payload = json.dumps(snapshot_of(job), separators=(",", ":"))
        initial_terminal = _is_terminal(job.status)

    async def stream():
        # Deferred import so the module remains importable without redis
        # installed (tests can then patch and exercise everything else).
        import asyncio
        import time as _time
        import redis.asyncio as aioredis

        yield f"event: snapshot\ndata: {initial_payload}\n\n"

        if initial_terminal:
            # Nothing more will happen — close cleanly.
            yield f"event: terminal\ndata: {initial_payload}\n\n"
            return

        client = aioredis.from_url(settings.redis_url, decode_responses=True)
        pubsub = client.pubsub()
        try:
            await pubsub.subscribe(channel_for(job_id))
        except Exception as exc:
            logger.exception("sse.subscribe.failed job_id=%s", job_id)
            yield f'event: error\ndata: {{"detail": "subscribe failed: {exc.__class__.__name__}"}}\n\n'
            await client.aclose()
            return

        last_heartbeat = _time.monotonic()
        try:
            while True:
                try:
                    message = await pubsub.get_message(
                        ignore_subscribe_messages=True,
                        timeout=_SSE_POLL_TIMEOUT_SECONDS,
                    )
                except asyncio.CancelledError:
                    raise
                except Exception:
                    logger.exception("sse.get_message.failed job_id=%s", job_id)
                    break

                if message is not None:
                    raw = message.get("data")
                    if isinstance(raw, bytes):
                        raw = raw.decode("utf-8", errors="replace")
                    if raw:
                        yield f"event: state\ndata: {raw}\n\n"
                        last_heartbeat = _time.monotonic()
                        try:
                            parsed = json.loads(raw)
                            if _is_terminal_snapshot(parsed):
                                yield f"event: terminal\ndata: {raw}\n\n"
                                break
                        except json.JSONDecodeError:
                            # Malformed publisher payload — keep the stream
                            # alive; the DB is the fallback.
                            logger.warning("sse.bad_payload job_id=%s", job_id)
                    continue

                now = _time.monotonic()
                if now - last_heartbeat >= _SSE_HEARTBEAT_SECONDS:
                    # SSE comment lines start with ':' and are ignored by
                    # clients; used purely to keep the TCP connection open.
                    yield ": heartbeat\n\n"
                    last_heartbeat = now
        finally:
            try:
                await pubsub.unsubscribe(channel_for(job_id))
                await pubsub.aclose()
            except Exception:
                pass
            try:
                await client.aclose()
            except Exception:
                pass

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={
            # Disable proxy buffering (nginx) so events flush immediately.
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )


@app.delete("/v1/videos/{job_id}", dependencies=[Depends(require_api_key)])
def delete_or_cancel_video(
    job_id: str,
    purge: bool = Query(
        default=False,
        description=(
            "Rejected (409) on an active job: cancel it first. Redundant on a "
            "terminal job, which DELETE always purges."
        ),
    ),
    session: Session = Depends(get_session),
):
    """Cancel a running job OR permanently delete a terminal one.

    The choice depends on the job's current status: an active job is cancelled
    cooperatively (unchanged from the previous behavior), a terminal one
    (completed / cancelled / failed_*) is fully purged — the DB row is
    removed AND `artifact_dir` is recursively deleted. `?purge=true` on an
    active job answers 409: a running render would keep writing into a
    deleted workspace, so cancel it first.

    Returns `VideoStatusResponse` on the cancel path so existing clients keep
    working; returns `{"job_id": ..., "status": "deleted"}` on the purge path
    since there is no row to reflect afterwards.
    """
    job = session.get(VideoJob, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="job not found")

    terminal = _is_terminal(job.status)

    if purge and not terminal:
        raise HTTPException(status_code=409, detail="job is still active: cancel it first (DELETE without purge), then purge")

    if terminal:
        # Best-effort workspace cleanup — a failed rmtree must not leave a
        # dangling DB row, so we log and continue.
        artifact_dir = job.artifact_dir
        session.delete(job)
        session.commit()
        if artifact_dir:
            import shutil

            try:
                shutil.rmtree(artifact_dir, ignore_errors=True)
            except Exception:
                logger.exception("api.job.purge.workspace_failed job_id=%s", job_id)
        logger.info("api.job.purged job_id=%s", job_id)
        return {"job_id": job_id, "status": "deleted"}

    # Cancel path — unchanged behavior for active jobs.
    job.status = "cancelled"
    job.error_message = "cancelled by user"
    session.add(job)
    session.commit()
    if job.celery_task_id:
        try:
            from video_api.celery_app import celery_app

            celery_app.control.revoke(job.celery_task_id)
        except Exception:
            logger.exception("api.job.revoke_failed job_id=%s", job_id)
    # A queued primary never reaches the worker's epilogue, so release its batch here.
    _abort_batch_secondaries(job.id, "cancelled")
    logger.info("api.job.cancelled job_id=%s", job_id)
    return _status_response(job)


@app.post(
    "/v1/videos/{job_id}/relaunch",
    response_model=VideoCreateResponse,
    status_code=202,
    dependencies=[Depends(require_api_key)],
)
def relaunch_video(job_id: str, session: Session = Depends(get_session)) -> VideoCreateResponse:
    """Enqueue a new job with the same request payload as `job_id`.

    Convenience for the Studio's "Relancer" button on failed jobs: no need to
    re-open the create form and re-type everything. The new job has its own
    id and artifact directory; the original row is left untouched so the
    history is preserved. Batches are not supported (a batch relaunch would
    need coordination across siblings)."""
    original = session.get(VideoJob, job_id)
    if original is None:
        raise HTTPException(status_code=404, detail="job not found")
    _require_llm_configured()
    if original.batch_id:
        raise HTTPException(
            status_code=422,
            detail="cannot relaunch a batch job; re-submit the batch create request instead",
        )

    new_id = str(uuid4())
    artifact_dir = str(job_root(settings.jobs_root, new_id))
    logger.info(
        "api.job.relaunch job_id=%s new_job_id=%s prompt_chars=%d",
        job_id,
        new_id,
        len(original.prompt or ""),
    )
    clone = VideoJob(
        id=new_id,
        prompt=original.prompt,
        theme=original.theme,
        language=original.language,
        target_duration_seconds=original.target_duration_seconds,
        quality_profile=original.quality_profile,
        production_config=original.production_config,
        callback_url=original.callback_url,
        status="queued",
        progress=0,
        current_step="queued",
        artifact_dir=artifact_dir,
    )
    session.add(clone)
    session.commit()
    clone.celery_task_id = _enqueue(new_id, session, clone)
    session.add(clone)
    session.commit()
    return VideoCreateResponse(
        job_id=new_id,
        status_url=f"/v1/videos/{new_id}",
        download_url=None,
        batch_id=None,
        jobs=None,
    )


@app.get("/v1/videos/{job_id}/download", dependencies=[Depends(require_api_key)])
def download_video(job_id: str, session: Session = Depends(get_session)) -> FileResponse:
    job = session.get(VideoJob, job_id)
    if job is None:
        logger.warning("api.job.download_not_found job_id=%s", job_id)
        raise HTTPException(status_code=404, detail="job not found")
    if job.status == "completed" and not job.final_video_path:
        raise HTTPException(
            status_code=410,
            detail=f"video purged: files are deleted {settings.job_ttl_days:g} days after the last update (VIDEO_API_JOB_TTL_DAYS)",
        )
    if job.status != "completed":
        logger.info("api.job.download_not_ready job_id=%s status=%s", job_id, job.status)
        raise HTTPException(status_code=409, detail="video is not ready")
    path = _safe_path(Path(job.final_video_path), settings.jobs_root)
    if not path.exists():
        logger.error("api.job.download_missing_file job_id=%s path=%s", job_id, path)
        raise HTTPException(status_code=404, detail="video artifact missing")
    logger.info("api.job.download job_id=%s path=%s", job_id, path)
    # The pipeline always writes "<slug>-en-final.mp4"; surface the real spoken
    # language in the download name so a batch's files don't all collide.
    download_name = path.name
    if job.language and job.language != "en":
        download_name = path.name.replace("-en-final", f"-{job.language}-final", 1)
    return FileResponse(path, media_type="video/mp4", filename=download_name)


@app.get("/v1/videos/{job_id}/report", dependencies=[Depends(require_api_key)])
def get_report(job_id: str, session: Session = Depends(get_session)) -> FileResponse:
    job = session.get(VideoJob, job_id)
    if job is None:
        logger.warning("api.job.report_not_found job_id=%s", job_id)
        raise HTTPException(status_code=404, detail="job not found")
    if not job.report_path:
        logger.info("api.job.report_not_available job_id=%s status=%s", job_id, job.status)
        raise HTTPException(status_code=404, detail="report not available")
    path = _safe_path(Path(job.report_path), settings.jobs_root)
    if not path.exists():
        logger.error("api.job.report_missing_file job_id=%s path=%s", job_id, path)
        raise HTTPException(status_code=404, detail="report artifact missing")
    logger.info("api.job.report job_id=%s path=%s", job_id, path)
    return FileResponse(path, media_type="application/json", filename=path.name)


@app.get("/v1/videos/{job_id}/artifacts/{artifact_path:path}", dependencies=[Depends(require_api_key)])
def get_artifact(job_id: str, artifact_path: str, session: Session = Depends(get_session)) -> FileResponse:
    """Serve any file from the job workspace (blueprint.json, logs/*, reports/*,
    snapshots, ...) — confined to the job's own directory (404 otherwise)."""
    job = session.get(VideoJob, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="job not found")
    workspace = Path(job.artifact_dir)
    path = _safe_path(workspace / artifact_path, workspace)
    if not path.exists() or not path.is_file():
        raise HTTPException(status_code=404, detail="artifact not found")
    logger.info("api.job.artifact job_id=%s path=%s", job_id, path)
    return FileResponse(path, filename=path.name)
