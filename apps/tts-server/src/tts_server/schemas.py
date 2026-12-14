"""HTTP contracts of the TTS server."""
from __future__ import annotations

from pydantic import BaseModel, Field, field_validator

# Keys become file names (<key>.wav) inside the job directory: the pattern is
# the path-traversal guard for the download endpoint.
KEY_PATTERN = r"^[A-Za-z0-9_.-]{1,80}$"


class BatchSegment(BaseModel):
    key: str = Field(pattern=KEY_PATTERN)
    text: str = Field(min_length=1)

    @field_validator("key")
    @classmethod
    def _key_is_not_the_reference(cls, key: str) -> str:
        # reference.wav is the uploaded voice reference of the job.
        if key.lower() == "reference":
            raise ValueError("segment key 'reference' is reserved")
        return key


class BatchRequest(BaseModel):
    segments: list[BatchSegment] = Field(min_length=1)
    language: str = "en"
    # Optional sanity check: if set, must match the model the server loaded.
    model: str | None = None
    model_revision: str | None = None
    consistent_voice: bool = True
    # Base64 WAV used as the voice-cloning reference for every segment.
    # Required by the qwen3 engine. MOSS only: when absent and
    # consistent_voice=true, the first generated segment anchors the rest.
    reference_audio_b64: str | None = None
    # Exact transcript of the reference clip. qwen3 conditions on it (ICL
    # mode; without it: explicit speaker-embedding-only fallback). MOSS
    # ignores it.
    reference_text: str | None = None


class SyncRequest(BaseModel):
    text: str = Field(min_length=1)
    language: str = "en"
    model: str | None = None
    model_revision: str | None = None
    reference_audio_b64: str | None = None
    reference_text: str | None = None


class JobCreated(BaseModel):
    job_id: str
    status: str
    status_url: str
