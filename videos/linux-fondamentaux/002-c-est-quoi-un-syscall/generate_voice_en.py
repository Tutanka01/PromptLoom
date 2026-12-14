#!/usr/bin/env python3
"""Generate synchronized English scene voiceover files."""

from __future__ import annotations

import argparse
import base64
import importlib.util
import json
import os
import shutil
import shlex
import subprocess
import sys
import time
import traceback
import wave
from pathlib import Path


ROOT = Path(__file__).resolve().parent
SEGMENTS_FILE = ROOT / "segments_en.json"
OUT_DIR = ROOT / "audio" / "en"
MOSS_WAV_CHANNELS = 1
MOSS_WAV_SAMPLE_RATE = 24000
MOSS_WAV_SAMPLE_WIDTH = 2


def bool_env(name: str, default: bool = False) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def run(command: list[str]) -> None:
    print("+", " ".join(command))
    subprocess.run(command, check=True)


def ffprobe_duration(path: Path) -> float:
    result = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "default=nk=1:nw=1",
            str(path),
        ],
        check=True,
        text=True,
        capture_output=True,
    )
    return float(result.stdout.strip())


def should_skip_existing(key: str, force: bool) -> bool:
    wav_path = OUT_DIR / f"{key}.wav"
    if force or not wav_path.exists():
        return False
    print(f"Reusing existing audio for {key}")
    return True


# Kokoro language code per spoken language. "a" = American English, "f" = French.
KOKORO_LANG_CODES = {"en": "a", "fr": "f"}


def generate_kokoro(segments: list[dict], voice: str, speed: float, lang: str, force: bool) -> None:
    import numpy as np
    import soundfile as sf
    from kokoro import KPipeline

    lang_code = KOKORO_LANG_CODES.get(lang.strip().lower(), "a")
    pipeline = KPipeline(lang_code=lang_code)
    for segment in segments:
        key = segment["key"]
        text = segment["text"]
        if should_skip_existing(key, force):
            continue
        wav_path = OUT_DIR / f"{key}.wav"
        print(f"Generating Kokoro segment {key}")
        chunks = []
        for _, _, audio in pipeline(text, voice=voice, speed=speed, split_pattern=r"\n+"):
            chunks.append(audio)
        if not chunks:
            raise RuntimeError(f"No audio generated for {key}")
        audio = np.concatenate(chunks)
        sf.write(str(wav_path), audio, 24000)


def generate_chatterbox_turbo(segments: list[dict], exaggeration: float, cfg_weight: float, temperature: float, force: bool) -> None:
    import torch
    import torchaudio as ta
    from chatterbox.tts_turbo import ChatterboxTurboTTS

    device = "mps" if torch.backends.mps.is_available() else "cpu"
    print(f"Loading Chatterbox Turbo on {device}")
    model = ChatterboxTurboTTS.from_pretrained(device=device)
    for segment in segments:
        key = segment["key"]
        text = segment["text"]
        if should_skip_existing(key, force):
            continue
        wav_path = OUT_DIR / f"{key}.wav"
        print(f"Generating Chatterbox Turbo segment {key}")
        wav = model.generate(
            text,
            exaggeration=exaggeration,
            cfg_weight=cfg_weight,
            temperature=temperature,
        )
        ta.save(str(wav_path), wav, model.sr)


def generate_chatterbox(segments: list[dict], exaggeration: float, cfg_weight: float, temperature: float, force: bool) -> None:
    import torch
    import torchaudio as ta
    from chatterbox.tts import ChatterboxTTS

    device = "mps" if torch.backends.mps.is_available() else "cpu"
    print(f"Loading Chatterbox on {device}")
    model = ChatterboxTTS.from_pretrained(device=device)
    for segment in segments:
        key = segment["key"]
        text = segment["text"]
        if should_skip_existing(key, force):
            continue
        wav_path = OUT_DIR / f"{key}.wav"
        print(f"Generating Chatterbox segment {key}")
        wav = model.generate(
            text,
            exaggeration=exaggeration,
            cfg_weight=cfg_weight,
            temperature=temperature,
        )
        ta.save(str(wav_path), wav, model.sr)


def write_openai_response(response, path: Path) -> None:
    if hasattr(response, "write_to_file"):
        response.write_to_file(path)
        return
    content = getattr(response, "content", None)
    if content is None and hasattr(response, "read"):
        content = response.read()
    if content is None:
        raise RuntimeError("OpenAI-compatible speech response did not expose bytes.")
    path.write_bytes(content)


def generate_openai(
    segments: list[dict],
    base_url: str | None,
    api_key: str | None,
    model: str,
    voice: str,
    response_format: str,
    speed: float,
    force: bool,
) -> None:
    from openai import OpenAI

    client = OpenAI(
        base_url=base_url or None,
        api_key=api_key or "not-needed",
    )
    for segment in segments:
        key = segment["key"]
        text = segment["text"]
        if should_skip_existing(key, force):
            continue
        wav_path = OUT_DIR / f"{key}.wav"
        source_path = wav_path if response_format == "wav" else OUT_DIR / f"{key}.openai.{response_format}"
        print(f"Generating OpenAI-compatible TTS segment {key} with model {model}")
        response = client.audio.speech.create(
            model=model,
            voice=voice,
            input=text,
            response_format=response_format,
            speed=speed,
        )
        write_openai_response(response, source_path)
        if response_format != "wav":
            if not shutil.which("ffmpeg"):
                raise SystemExit("ffmpeg is required to convert OpenAI-compatible TTS audio to WAV.")
            run(
                [
                    "ffmpeg",
                    "-y",
                    "-i",
                    str(source_path),
                    "-ar",
                    "24000",
                    "-ac",
                    "1",
                    "-c:a",
                    "pcm_s16le",
                    str(wav_path),
                ]
            )


def _select_torch_device(requested: str) -> str:
    import torch

    requested = (requested or "auto").strip().lower()
    if requested != "auto":
        return requested
    if torch.cuda.is_available():
        return "cuda"
    if getattr(torch.backends, "mps", None) and torch.backends.mps.is_available():
        return "mps"
    return "cpu"


def _select_moss_dtype(requested: str, device: str):
    import torch

    requested = (requested or "auto").strip().lower()
    if requested in {"float32", "fp32"}:
        return torch.float32
    if requested in {"float16", "fp16"}:
        return torch.float16
    if requested in {"bfloat16", "bf16"}:
        return torch.bfloat16
    # The checkpoint is BF16. On CPU this avoids materializing the 8B params as
    # fp32, which can double RAM usage and get the worker killed while loading.
    return torch.bfloat16 if device in {"cpu", "cuda"} else torch.float32


MOSS_LANGUAGE_NAMES = {
    "zh": "Chinese",
    "yue": "Cantonese",
    "en": "English",
    "ar": "Arabic",
    "cs": "Czech",
    "da": "Danish",
    "de": "German",
    "nl": "Dutch",
    "es": "Spanish",
    "fr": "French",
    "fi": "Finnish",
    "el": "Greek",
    "he": "Hebrew",
    "hi": "Hindi",
    "hu": "Hungarian",
    "it": "Italian",
    "ja": "Japanese",
    "ko": "Korean",
    "mk": "Macedonian",
    "ms": "Malay",
    "fa": "Persian",
    "pl": "Polish",
    "pt": "Portuguese",
    "ro": "Romanian",
    "ru": "Russian",
    "sw": "Swahili",
    "sv": "Swedish",
    "tl": "Tagalog",
    "th": "Thai",
    "tr": "Turkish",
    "vi": "Vietnamese",
}


def _moss_language_name(language: str) -> str:
    language = (language or "").strip()
    code = language.lower().replace("_", "-").split("-", 1)[0]
    if code not in MOSS_LANGUAGE_NAMES:
        supported = ", ".join(sorted(MOSS_LANGUAGE_NAMES))
        raise RuntimeError(f"MOSS-TTS does not support language {language!r}. Supported codes: {supported}")
    return MOSS_LANGUAGE_NAMES[code]


class _FormatDict(dict):
    def __missing__(self, key: str) -> str:
        return ""


def _run_moss_command_template(
    template: str,
    *,
    key: str,
    text: str,
    language: str,
    model: str,
    wav_path: Path,
    reference_audio: str,
    reference_text: str,
) -> None:
    text_file = OUT_DIR / f"{key}.txt"
    text_file.write_text(text, encoding="utf-8")
    values = _FormatDict(
        key=key,
        text=text,
        text_json=json.dumps(text, ensure_ascii=False),
        text_file=str(text_file),
        language=language,
        model=model,
        output=str(wav_path),
        reference_audio=reference_audio,
        reference_text=reference_text,
    )
    command = shlex.split(template.format_map(values))
    run(command)
    if not wav_path.exists():
        raise RuntimeError(f"MOSS command did not write expected WAV: {wav_path}")


def _resolve_moss_attn_implementation(device: str, dtype) -> str:
    import torch

    if (
        device == "cuda"
        and importlib.util.find_spec("flash_attn") is not None
        and dtype in {torch.float16, torch.bfloat16}
    ):
        major, _ = torch.cuda.get_device_capability()
        if major >= 8:
            return "flash_attention_2"
    if device == "cuda":
        return "sdpa"
    return "eager"


def _load_moss_generator(model_id: str, device: str, dtype_name: str):
    import torch
    from transformers import AutoModel, AutoProcessor

    if device == "cuda":
        torch.backends.cuda.enable_cudnn_sdp(False)
        torch.backends.cuda.enable_flash_sdp(True)
        torch.backends.cuda.enable_mem_efficient_sdp(True)
        torch.backends.cuda.enable_math_sdp(True)
    dtype = _select_moss_dtype(dtype_name, device)
    attn_implementation = _resolve_moss_attn_implementation(device, dtype)
    print(f"[INFO] MOSS dtype={dtype} attn_implementation={attn_implementation}")
    processor = AutoProcessor.from_pretrained(model_id, trust_remote_code=True)
    processor.audio_tokenizer = processor.audio_tokenizer.to(device)
    model = AutoModel.from_pretrained(
        model_id,
        trust_remote_code=True,
        attn_implementation=attn_implementation,
        torch_dtype=dtype,
        low_cpu_mem_usage=True,
    ).to(device)
    model.eval()
    return processor, model


def _generate_moss_audio(
    processor,
    model,
    text: str,
    language: str,
    reference_audio: str,
    wav_path: Path,
) -> None:
    import soundfile as sf
    import torch

    device = next(model.parameters()).device
    language_name = _moss_language_name(language)
    reference = [reference_audio] if reference_audio else None
    conversation = [processor.build_user_message(text=text, language=language_name, reference=reference)]
    with torch.no_grad():
        batch = processor([conversation], mode="generation")
        input_ids = batch["input_ids"].to(device)
        attention_mask = batch["attention_mask"].to(device)
        outputs = model.generate(
            input_ids=input_ids,
            attention_mask=attention_mask,
            max_new_tokens=4096,
        )
        messages = [message for message in processor.decode(outputs) if message is not None]
        if not messages or not messages[0].audio_codes_list:
            raise RuntimeError("MOSS TTS returned no decoded audio.")
        audio = messages[0].audio_codes_list[0]
        # soundfile instead of torchaudio.save: torchaudio >= 2.9 needs the
        # optional `torchcodec` package to save, which is not installed.
        sf.write(
            str(wav_path),
            audio.to(torch.float32).cpu().numpy(),
            processor.model_config.sampling_rate,
            subtype="PCM_16",
        )


def generate_moss(
    segments: list[dict],
    model_id: str,
    language: str,
    voice: str,
    reference_audio: str,
    reference_text: str,
    device: str,
    dtype: str,
    command_template: str,
    force: bool,
    consistent_voice: bool,
) -> None:
    resolved_device = _select_torch_device(device)
    generator = None
    if not command_template:
        print(f"Loading MOSS TTS model {model_id} on {resolved_device}")
        generator = _load_moss_generator(model_id, resolved_device, dtype)

    anchor_reference_audio = reference_audio
    if consistent_voice and anchor_reference_audio:
        print(f"Using configured MOSS voice reference: {anchor_reference_audio}")
    if consistent_voice and command_template and "{reference_audio}" not in command_template:
        print(
            "Warning: --moss-command does not include {reference_audio}; "
            "automatic MOSS voice anchoring may have no effect."
        )

    for segment in segments:
        key = segment["key"]
        text = segment["text"]
        wav_path = OUT_DIR / f"{key}.wav"
        if should_skip_existing(key, force):
            if consistent_voice and not anchor_reference_audio and wav_path.exists():
                anchor_reference_audio = str(wav_path.resolve())
                print(f"Using existing {key} audio as MOSS voice reference for following segments")
            continue
        print(f"Generating MOSS TTS segment {key} language={language} model={model_id}")
        if command_template:
            _run_moss_command_template(
                command_template,
                key=key,
                text=text,
                language=language,
                model=model_id,
                wav_path=wav_path,
                reference_audio=anchor_reference_audio,
                reference_text=reference_text,
            )
        else:
            processor, model = generator
            if voice:
                print("Warning: --moss-voice is not used by the native MOSS-TTS generator.")
            if reference_text:
                print("Warning: --moss-reference-text is not used by the native MOSS-TTS generator.")
            _generate_moss_audio(processor, model, text, language, anchor_reference_audio, wav_path)
        if consistent_voice and not anchor_reference_audio:
            anchor_reference_audio = str(wav_path.resolve())
            print(f"Using generated {key} audio as MOSS voice reference for following segments")


# Last line printed on a TTSServerError; the video worker (video_api.pipeline.voice)
# reads it to fail the job without an LLM repair, keeping the server's message.
TTS_SERVER_ERROR_MARKER = "TTS_SERVER_ERROR:"


class TTSServerError(RuntimeError):
    """The TTS server refused, lost or failed the batch: rewriting the narration cannot fix it."""


class TTSServerUnreachable(TTSServerError):
    """The TTS server did not answer at all (refused, DNS, network timeout)."""


def _request_json(method: str, url: str, api_key: str, payload: dict | None = None, timeout: float = 120.0) -> dict:
    import urllib.error
    import urllib.request

    headers = {"Accept": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    data = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        try:
            detail = error.read().decode("utf-8", "replace")[:500]
        except Exception:
            detail = ""
        message = f"TTS server returned HTTP {error.code} for {url}: {detail}"
        # 413 = a segment too long or too many segments: a shorter narration fixes it.
        if error.code == 413:
            raise RuntimeError(message) from error
        raise TTSServerError(message) from error
    except (urllib.error.URLError, TimeoutError) as error:
        reason = getattr(error, "reason", error)
        raise TTSServerUnreachable(f"TTS server unreachable at {url}: {reason}") from error


def _download_file(url: str, api_key: str, dest: Path, timeout: float = 600.0) -> None:
    import urllib.error
    import urllib.request

    headers = {}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    request = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response, dest.open("wb") as handle:
            shutil.copyfileobj(response, handle)
    except urllib.error.URLError as error:
        raise TTSServerError(f"Failed to download {url}: {error}") from error


def _validate_moss_wav(path: Path, expected_duration: float | None = None) -> float:
    """Validate a complete canonical MOSS WAV and return its exact duration."""
    size = path.stat().st_size
    with path.open("rb") as handle:
        header = handle.read(12)
    if len(header) != 12 or header[:4] != b"RIFF" or header[8:] != b"WAVE":
        raise RuntimeError(f"Invalid MOSS WAV header: {path.name}")
    declared_size = int.from_bytes(header[4:8], "little") + 8
    if declared_size > size:
        raise RuntimeError(
            f"Truncated MOSS WAV: {path.name} declares {declared_size} bytes, downloaded {size}"
        )

    try:
        with wave.open(str(path), "rb") as handle:
            channels = handle.getnchannels()
            sample_width = handle.getsampwidth()
            sample_rate = handle.getframerate()
            frame_count = handle.getnframes()
            compression = handle.getcomptype()
            payload = handle.readframes(frame_count)
    except (EOFError, OSError, wave.Error) as error:
        raise RuntimeError(f"Invalid MOSS WAV container {path.name}: {error}") from error

    if compression != "NONE" or sample_width != MOSS_WAV_SAMPLE_WIDTH:
        raise RuntimeError(
            f"Invalid MOSS WAV encoding for {path.name}: expected PCM16, "
            f"got compression={compression} sample_width={sample_width}"
        )
    if channels != MOSS_WAV_CHANNELS:
        raise RuntimeError(
            f"Invalid MOSS WAV channels for {path.name}: "
            f"expected {MOSS_WAV_CHANNELS}, got {channels}"
        )
    if sample_rate != MOSS_WAV_SAMPLE_RATE:
        raise RuntimeError(
            f"Invalid MOSS WAV sample rate for {path.name}: "
            f"expected {MOSS_WAV_SAMPLE_RATE}, got {sample_rate}"
        )
    if frame_count <= 0:
        raise RuntimeError(f"Empty MOSS WAV: {path.name}")
    expected_payload_size = frame_count * channels * sample_width
    if len(payload) != expected_payload_size:
        raise RuntimeError(
            f"Truncated MOSS WAV payload for {path.name}: "
            f"expected {expected_payload_size} bytes, got {len(payload)}"
        )

    duration = frame_count / float(sample_rate)
    if expected_duration is not None and abs(duration - float(expected_duration)) > 0.05:
        raise RuntimeError(
            f"MOSS WAV duration mismatch for {path.name}: "
            f"server={float(expected_duration):.3f}s downloaded={duration:.3f}s"
        )
    return duration


def _download_moss_wav_atomic(
    url: str,
    api_key: str,
    dest: Path,
    expected_duration: float | None = None,
) -> None:
    part_path = dest.with_suffix(f"{dest.suffix}.part")
    part_path.unlink(missing_ok=True)
    try:
        _download_file(url, api_key, part_path)
        _validate_moss_wav(part_path, expected_duration)
        os.replace(part_path, dest)
    finally:
        part_path.unlink(missing_ok=True)


def _absolute_url(base: str, url: str) -> str:
    if url.startswith("http://") or url.startswith("https://"):
        return url
    return base + url


def generate_moss_remote(
    segments: list[dict],
    server_url: str,
    api_key: str,
    model_id: str,
    language: str,
    reference_audio: str,
    consistent_voice: bool,
    force: bool,
    timeout_seconds: float,
    poll_seconds: float = 2.0,
) -> None:
    """Synthesize the missing segments on the remote GPU TTS server (apps/tts-server).

    Only segments without a local WAV are sent. To keep the timbre stable when
    part of the audio is already cached locally, the first available WAV (or the
    configured reference) is uploaded as the voice-cloning reference; otherwise
    the server anchors on its own first generated segment.
    """
    if not server_url.strip():
        raise SystemExit(
            "moss-remote engine requires --tts-server-url (or VIDEO_API_TTS_SERVER_URL)."
        )
    base = server_url.strip().rstrip("/")

    pending = []
    for segment in segments:
        if should_skip_existing(segment["key"], force):
            continue
        pending.append({"key": segment["key"], "text": segment["text"]})
    if not pending:
        print("All segments already exist locally; skipping the TTS server call")
        return

    reference_path: Path | None = None
    if reference_audio:
        reference_path = Path(reference_audio)
        if not reference_path.exists():
            raise SystemExit(f"Reference audio not found: {reference_path}")
    elif consistent_voice:
        for segment in segments:
            wav_path = OUT_DIR / f"{segment['key']}.wav"
            if wav_path.exists():
                reference_path = wav_path
                break
    reference_b64 = None
    if reference_path is not None:
        reference_b64 = base64.b64encode(reference_path.read_bytes()).decode("ascii")
        print(f"Uploading {reference_path.name} as the MOSS voice reference")

    payload = {
        "model": model_id or None,
        "language": language,
        "consistent_voice": consistent_voice,
        "segments": pending,
        "reference_audio_b64": reference_b64,
    }
    _run_remote_batch(base, api_key, payload, timeout_seconds, poll_seconds, "MOSS TTS")


def generate_qwen3_remote(
    segments: list[dict],
    server_url: str,
    api_key: str,
    model_id: str,
    model_revision: str,
    language: str,
    reference_audio: str,
    reference_text: str,
    force: bool,
    timeout_seconds: float,
    poll_seconds: float = 2.0,
) -> None:
    """Synthesize the missing segments with Qwen3-TTS on the remote GPU server.

    Every segment clones the same fixed voice-bank reference: the clip and its
    exact transcript are uploaded with the batch (the server is another
    machine). There is no anchoring on a generated segment. The server rejects
    a different model/revision (HTTP 409) or an unsupported language (422).
    """
    if not server_url.strip():
        raise SystemExit(
            "qwen3-remote engine requires --tts-server-url (or VIDEO_API_TTS_SERVER_URL)."
        )
    if not reference_audio:
        raise SystemExit(
            "qwen3-remote needs a voice: set VIDEO_API_QWEN3_TTS_VOICE to a voice-bank id "
            "or pass `voice` in the request (VIDEO_API_QWEN3_TTS_REFERENCE_AUDIO is empty)."
        )
    reference_path = Path(reference_audio)
    if not reference_path.is_file():
        raise SystemExit(f"Qwen3 voice reference not found: {reference_path}")
    base = server_url.strip().rstrip("/")
    pending = [
        {"key": segment["key"], "text": segment["text"]}
        for segment in segments
        if not should_skip_existing(segment["key"], force)
    ]
    if not pending:
        print("All segments already exist locally; skipping the TTS server call")
        return
    reference_text = reference_text.strip()
    if not reference_text:
        print(
            f"Warning: voice {reference_path.name} has no reference_text: Qwen3 falls back to "
            "speaker-embedding-only cloning (lower quality). Add the clip's exact transcript "
            "to its voice-bank sidecar."
        )
    print(f"Uploading {reference_path.name} as the Qwen3 voice reference")
    payload = {
        "model": model_id or None,
        "model_revision": model_revision or None,
        "language": language,
        "consistent_voice": False,
        "segments": pending,
        "reference_audio_b64": base64.b64encode(reference_path.read_bytes()).decode("ascii"),
        "reference_text": reference_text or None,
    }
    _run_remote_batch(base, api_key, payload, timeout_seconds, poll_seconds, "Qwen3 TTS")


def _run_remote_batch(
    base: str,
    api_key: str,
    payload: dict,
    timeout_seconds: float,
    poll_seconds: float,
    label: str,
) -> None:
    """Submit one batch to the TTS server, then download each WAV as it lands."""
    pending = payload["segments"]
    print(f"Submitting {len(pending)} segment(s) to TTS server {base}")
    created = _request_json("POST", f"{base}/v1/tts/batch", api_key, payload)
    job_url = f"{base}/v1/jobs/{created['job_id']}"

    # A server that answers is waited for, however slow: on a CPU one segment
    # (or the first model download) can outlast any fixed budget, and giving up
    # would leave the server synthesizing for nobody while a retry queues behind
    # it. The worker's command timeout bounds the whole step; timeout_seconds
    # only bounds how long the server may stay unreachable mid-job.
    deadline = time.monotonic() + timeout_seconds
    reported_done = -1
    pending_keys = {segment["key"] for segment in pending}
    downloaded_keys: set[str] = set()
    while True:
        try:
            state = _request_json("GET", job_url, api_key)
        except TTSServerUnreachable as error:
            if time.monotonic() > deadline:
                raise TTSServerError(
                    f"TTS server job {created['job_id']}: server unreachable for more than "
                    f"{timeout_seconds:.0f}s ({error})"
                ) from error
            time.sleep(poll_seconds)
            continue
        deadline = time.monotonic() + timeout_seconds
        state_segments = state.get("segments", [])
        seen_keys: set[str] = set()
        for remote_segment in state_segments:
            key = remote_segment.get("key")
            if key not in pending_keys:
                raise TTSServerError(
                    f"TTS server job {created['job_id']} returned unexpected segment key {key!r}"
                )
            if key in seen_keys:
                raise TTSServerError(
                    f"TTS server job {created['job_id']} returned duplicate segment key {key!r}"
                )
            seen_keys.add(key)
            if remote_segment.get("status") != "done" or key in downloaded_keys:
                continue
            wav_url = remote_segment.get("wav_url")
            if not wav_url:
                raise TTSServerError(
                    f"TTS server job {created['job_id']} marked {key} done without a wav_url"
                )
            wav_path = OUT_DIR / f"{key}.wav"
            _download_moss_wav_atomic(
                _absolute_url(base, wav_url),
                api_key,
                wav_path,
                remote_segment.get("duration_seconds"),
            )
            downloaded_keys.add(key)
            # Progress line parsed by the video worker (one per segment).
            print(f"Generating {label} segment {key} (downloaded, cached={remote_segment.get('cached')})")

        if state["status"] == "failed":
            raise TTSServerError(
                f"TTS server job {created['job_id']} failed: {state.get('error')}"
            )
        if state["status"] == "completed":
            missing = pending_keys - downloaded_keys
            if missing:
                raise TTSServerError(
                    f"TTS server job {created['job_id']} completed without downloadable WAVs: "
                    f"{', '.join(sorted(missing))}"
                )
            break
        done = len(downloaded_keys)
        if done != reported_done:
            print(f"TTS server progress: {done}/{len(pending)} segment(s) done")
            reported_done = done
        time.sleep(poll_seconds)


def write_duration_files(segments: list[dict], tail_padding: float) -> None:
    durations = {}
    concat_lines = []
    for segment in segments:
        key = segment["key"]
        wav_path = OUT_DIR / f"{key}.wav"
        padded_wav_path = OUT_DIR / f"{key}.padded.wav"
        if not wav_path.exists():
            raise FileNotFoundError(wav_path)
        target_duration = round(ffprobe_duration(wav_path) + tail_padding, 3)
        durations[key] = target_duration
        run(
            [
                "ffmpeg",
                "-y",
                "-i",
                str(wav_path),
                "-af",
                "apad",
                "-t",
                f"{target_duration:.3f}",
                "-ar",
                "24000",
                "-ac",
                "1",
                "-c:a",
                "pcm_s16le",
                str(padded_wav_path),
            ]
        )
        concat_lines.append(f"file '{padded_wav_path.resolve()}'")

    (OUT_DIR / "durations.json").write_text(json.dumps(durations, indent=2) + "\n", encoding="utf-8")
    (OUT_DIR / "audio_concat.txt").write_text("\n".join(concat_lines) + "\n", encoding="utf-8")
    run(
        [
            "ffmpeg",
            "-y",
            "-f",
            "concat",
            "-safe",
            "0",
            "-i",
            str(OUT_DIR / "audio_concat.txt"),
            "-c:a",
            "pcm_s16le",
            str(OUT_DIR / "voiceover_en.wav"),
        ]
    )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--engine",
        choices=["kokoro", "chatterbox", "chatterbox-turbo", "openai", "moss", "moss-remote", "qwen3-remote"],
        default="chatterbox",
    )
    parser.add_argument("--kokoro-voice", default="af_bella")
    parser.add_argument("--kokoro-speed", type=float, default=0.92)
    parser.add_argument("--kokoro-lang", default="en", help="Spoken language for Kokoro: en or fr.")
    parser.add_argument("--exaggeration", type=float, default=0.45)
    parser.add_argument("--cfg-weight", type=float, default=0.55)
    parser.add_argument("--temperature", type=float, default=0.55)
    parser.add_argument("--tail-padding", type=float, default=0.45)
    parser.add_argument(
        "--moss-model",
        default=os.getenv("VIDEO_API_MOSS_TTS_MODEL", "OpenMOSS-Team/MOSS-TTS-v1.5"),
    )
    parser.add_argument("--moss-language", default=os.getenv("VIDEO_API_MOSS_TTS_LANGUAGE", "en"))
    parser.add_argument("--moss-voice", default=os.getenv("VIDEO_API_MOSS_TTS_VOICE", ""))
    parser.add_argument("--moss-reference-audio", default=os.getenv("VIDEO_API_MOSS_TTS_REFERENCE_AUDIO", ""))
    parser.add_argument("--moss-reference-text", default=os.getenv("VIDEO_API_MOSS_TTS_REFERENCE_TEXT", ""))
    parser.set_defaults(moss_consistent_voice=bool_env("VIDEO_API_MOSS_TTS_CONSISTENT_VOICE", True))
    parser.add_argument(
        "--moss-consistent-voice",
        dest="moss_consistent_voice",
        action="store_true",
        help="Use the first generated/reused MOSS segment as a voice reference for later segments.",
    )
    parser.add_argument(
        "--no-moss-consistent-voice",
        dest="moss_consistent_voice",
        action="store_false",
        help="Disable automatic MOSS voice anchoring between segments.",
    )
    parser.add_argument("--moss-device", default=os.getenv("VIDEO_API_MOSS_TTS_DEVICE", "auto"))
    parser.add_argument("--moss-dtype", default=os.getenv("VIDEO_API_MOSS_TTS_DTYPE", "auto"))
    parser.add_argument(
        "--moss-command",
        default=os.getenv("VIDEO_API_MOSS_TTS_COMMAND", ""),
        help=(
            "Optional per-segment command template. Placeholders: {text_file}, "
            "{text_json}, {output}, {language}, {model}, {reference_audio}, {reference_text}."
        ),
    )
    parser.add_argument(
        "--tts-server-url",
        default=os.getenv("VIDEO_API_TTS_SERVER_URL", ""),
        help="Base URL of the remote GPU TTS server (apps/tts-server), e.g. http://gpu-host:8100.",
    )
    parser.add_argument(
        "--tts-server-api-key",
        default=os.getenv("VIDEO_API_TTS_SERVER_API_KEY", ""),
    )
    parser.add_argument(
        "--tts-server-timeout",
        type=float,
        default=float(os.getenv("VIDEO_API_TTS_SERVER_TIMEOUT", "3600")),
        help="Max seconds the TTS server may stay unreachable while a batch job runs "
        "(a slow server that answers is always waited for).",
    )
    parser.add_argument("--tts-server-poll", type=float, default=2.0)
    parser.add_argument(
        "--qwen3-model",
        default=os.getenv("VIDEO_API_QWEN3_TTS_MODEL", "Qwen/Qwen3-TTS-12Hz-1.7B-Base"),
    )
    parser.add_argument(
        "--qwen3-model-revision",
        default=os.getenv("VIDEO_API_QWEN3_TTS_MODEL_REVISION", ""),
        help="Commit the TTS server must run (checked server-side, HTTP 409 otherwise).",
    )
    parser.add_argument("--qwen3-language", default=os.getenv("VIDEO_API_VOICE_LANGUAGE", "en"))
    parser.add_argument(
        "--qwen3-reference-audio", default=os.getenv("VIDEO_API_QWEN3_TTS_REFERENCE_AUDIO", "")
    )
    parser.add_argument(
        "--qwen3-reference-text", default=os.getenv("VIDEO_API_QWEN3_TTS_REFERENCE_TEXT", "")
    )
    parser.add_argument("--openai-base-url", default=os.getenv("OPENAI_BASE_URL", ""))
    parser.add_argument("--openai-api-key", default=os.getenv("OPENAI_API_KEY", ""))
    parser.add_argument(
        "--openai-tts-model",
        default=os.getenv("VIDEO_API_OPENAI_TTS_MODEL") or os.getenv("OPENAI_TTS_MODEL") or "tts-1",
    )
    parser.add_argument(
        "--openai-tts-voice",
        default=os.getenv("VIDEO_API_OPENAI_TTS_VOICE") or os.getenv("OPENAI_TTS_VOICE") or "alloy",
    )
    parser.add_argument(
        "--openai-tts-format",
        choices=["wav", "mp3", "opus", "aac", "flac", "pcm"],
        default=os.getenv("VIDEO_API_OPENAI_TTS_FORMAT", "wav"),
    )
    parser.add_argument(
        "--openai-tts-speed",
        type=float,
        default=float(os.getenv("VIDEO_API_OPENAI_TTS_SPEED", "1.0")),
    )
    parser.add_argument("--force", action="store_true", help="Regenerate audio even when a segment WAV already exists.")
    args = parser.parse_args()

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    segments = json.loads(SEGMENTS_FILE.read_text(encoding="utf-8"))["segments"]

    if args.engine == "kokoro":
        generate_kokoro(segments, args.kokoro_voice, args.kokoro_speed, args.kokoro_lang, args.force)
    elif args.engine == "chatterbox":
        generate_chatterbox(segments, args.exaggeration, args.cfg_weight, args.temperature, args.force)
    elif args.engine == "chatterbox-turbo":
        generate_chatterbox_turbo(segments, args.exaggeration, args.cfg_weight, args.temperature, args.force)
    elif args.engine == "openai":
        generate_openai(
            segments,
            args.openai_base_url,
            args.openai_api_key,
            args.openai_tts_model,
            args.openai_tts_voice,
            args.openai_tts_format,
            args.openai_tts_speed,
            args.force,
        )
    elif args.engine == "qwen3-remote":
        generate_qwen3_remote(
            segments,
            server_url=args.tts_server_url,
            api_key=args.tts_server_api_key,
            model_id=args.qwen3_model,
            model_revision=args.qwen3_model_revision,
            language=args.qwen3_language,
            reference_audio=args.qwen3_reference_audio,
            reference_text=args.qwen3_reference_text,
            force=args.force,
            timeout_seconds=args.tts_server_timeout,
            poll_seconds=args.tts_server_poll,
        )
    elif args.engine == "moss-remote":
        generate_moss_remote(
            segments,
            server_url=args.tts_server_url,
            api_key=args.tts_server_api_key,
            model_id=args.moss_model,
            language=args.moss_language,
            reference_audio=args.moss_reference_audio,
            consistent_voice=args.moss_consistent_voice,
            force=args.force,
            timeout_seconds=args.tts_server_timeout,
            poll_seconds=args.tts_server_poll,
        )
    else:
        generate_moss(
            segments,
            args.moss_model,
            args.moss_language,
            args.moss_voice,
            args.moss_reference_audio,
            args.moss_reference_text,
            args.moss_device,
            args.moss_dtype,
            args.moss_command,
            args.force,
            args.moss_consistent_voice,
        )

    write_duration_files(segments, args.tail_padding)
    print(f"Wrote {OUT_DIR / 'voiceover_en.wav'}")


if __name__ == "__main__":
    try:
        main()
    except TTSServerError as error:
        traceback.print_exc()
        print(f"{TTS_SERVER_ERROR_MARKER} {error}", file=sys.stderr, flush=True)
        sys.exit(1)
