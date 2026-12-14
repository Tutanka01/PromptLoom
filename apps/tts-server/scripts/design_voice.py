#!/usr/bin/env python3
"""Design a licence-clean narration voice for the PromptLoom voice bank.

NOT YET EXECUTED against the real model: written from the qwen-tts 0.1.1
sources and the model card. Run it once on the GPU host and listen to the clip
before using it as a voice.

Qwen3-TTS VoiceDesign (Apache-2.0) speaks ``--text`` in the voice described by
``--description``; the script then writes the voice-bank pair read by
apps/video-api (see apps/video-api/voice-bank/README.md):

    <out-dir>/<voice-id>.wav   PCM16 mono 24 kHz reference clip
    <out-dir>/<voice-id>.json  label, description, languages, reference_text

This is the model card's "Voice Design then Clone" workflow: the Base model
(qwen3 engine) then clones this clip together with its exact transcript.

Run inside the speech server image on the GPU host (needs CUDA):

    docker compose run --rm -v "$PWD/voices:/out" tts \\
      python /app/scripts/design_voice.py --voice-id narrateur-fr --language fr \\
        --description "Voix masculine posee, la quarantaine, timbre chaud, debit calme" \\
        --text "Bonjour. Aujourd'hui, nous allons voir comment un programme parle au noyau." \\
        --out-dir /out
"""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

from tts_server.engine import QWEN3_LANGUAGE_NAMES

MODEL = "Qwen/Qwen3-TTS-12Hz-1.7B-VoiceDesign"
REVISION = "5ecdb67327fd37bb2e042aab12ff7391903235d3"
SAMPLE_RATE = 24000
# Same rule as the voice ids of apps/video-api (voices.py _BANK_ID_RE).
VOICE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--voice-id", required=True, help="Voice-bank id, e.g. narrateur-fr.")
    parser.add_argument(
        "--language", required=True, help=f"Code: {', '.join(sorted(QWEN3_LANGUAGE_NAMES))}."
    )
    parser.add_argument("--description", required=True, help="Natural-language voice description.")
    parser.add_argument(
        "--text", required=True, help="What the clip says (5-20 s); becomes reference_text."
    )
    parser.add_argument("--label", default="", help="Display name in GET /v1/voices.")
    parser.add_argument("--out-dir", default=".", help="Where the .wav/.json pair is written.")
    parser.add_argument("--seed", type=int, default=None, help="Fix sampling to redo a take.")
    parser.add_argument("--device", default="cuda:0")
    parser.add_argument("--model", default=MODEL)
    parser.add_argument("--revision", default=REVISION, help="Pinned 40-character commit SHA.")
    parser.add_argument("--force", action="store_true", help="Overwrite an existing voice.")
    args = parser.parse_args(argv)

    if not VOICE_ID_RE.fullmatch(args.voice_id):
        parser.error("--voice-id: letters, digits, '-' or '_' only (max 64), no leading symbol")
    code = args.language.strip().lower()
    if code not in QWEN3_LANGUAGE_NAMES:
        parser.error(f"--language {args.language!r} is not spoken by Qwen3-TTS")
    text, description = args.text.strip(), args.description.strip()
    if not text or not description:
        parser.error("--text and --description must not be empty")
    out_dir = Path(args.out_dir)
    wav_path = out_dir / f"{args.voice_id}.wav"
    json_path = out_dir / f"{args.voice_id}.json"
    if not args.force and (wav_path.exists() or json_path.exists()):
        parser.error(f"{wav_path} or {json_path} already exists (use --force)")

    import soundfile as sf
    import torch
    from huggingface_hub import snapshot_download
    from qwen_tts import Qwen3TTSModel

    if args.seed is not None:
        torch.manual_seed(args.seed)
    snapshot = snapshot_download(repo_id=args.model, revision=args.revision)
    model = Qwen3TTSModel.from_pretrained(
        snapshot, device_map=args.device, dtype=torch.bfloat16, attn_implementation="sdpa"
    )
    wavs, sample_rate = model.generate_voice_design(
        text=text, language=QWEN3_LANGUAGE_NAMES[code], instruct=description
    )
    wav = wavs[0]
    if int(sample_rate) != SAMPLE_RATE or getattr(wav, "ndim", 1) != 1 or len(wav) == 0:
        raise SystemExit(f"unexpected output: {sample_rate} Hz, shape {getattr(wav, 'shape', None)}")
    seconds = len(wav) / float(sample_rate)
    if not 3.0 <= seconds <= 20.0:
        print(f"Warning: the clip lasts {seconds:.1f} s; 5-20 s clones best. Adjust --text.")

    out_dir.mkdir(parents=True, exist_ok=True)
    sf.write(str(wav_path), wav, sample_rate, subtype="PCM_16")
    sidecar = {
        "label": args.label or args.voice_id,
        "description": description,
        "languages": [code],
        "reference_text": text,
        # Provenance: a synthetic voice, no real speaker's recording involved.
        "source": {"model": args.model, "revision": args.revision, "seed": args.seed},
    }
    json_path.write_text(json.dumps(sidecar, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote {wav_path} ({seconds:.1f} s) and {json_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
