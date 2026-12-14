"""scripts/design_voice.py against a fake qwen_tts (the real run needs a GPU)."""
from __future__ import annotations

import importlib.util
import json
import sys
import types
from pathlib import Path

import pytest

_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "design_voice.py"


def _load_script():
    spec = importlib.util.spec_from_file_location("design_voice", _SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture()
def fakes(monkeypatch):
    calls: dict = {}

    class _Model:
        def generate_voice_design(self, **kwargs):
            calls["design"] = kwargs
            return [[0.0] * 24000 * 6], 24000

    class _Qwen3TTSModel:
        @staticmethod
        def from_pretrained(path, **kwargs):
            calls["load"] = (path, kwargs)
            return _Model()

    qwen_tts = types.ModuleType("qwen_tts")
    qwen_tts.Qwen3TTSModel = _Qwen3TTSModel
    torch = types.ModuleType("torch")
    torch.bfloat16 = "bf16"
    torch.manual_seed = lambda seed: calls.setdefault("seed", seed)
    hub = types.ModuleType("huggingface_hub")
    hub.snapshot_download = lambda **kwargs: calls.setdefault("snapshot", kwargs) and "/snap"
    soundfile = types.ModuleType("soundfile")
    soundfile.write = lambda path, data, rate, subtype=None: Path(path).write_bytes(b"RIFF")
    for name, module in {
        "qwen_tts": qwen_tts,
        "torch": torch,
        "huggingface_hub": hub,
        "soundfile": soundfile,
    }.items():
        monkeypatch.setitem(sys.modules, name, module)
    return calls


def test_design_writes_a_voice_bank_pair(tmp_path, fakes) -> None:
    script = _load_script()
    code = script.main(
        [
            "--voice-id", "narrateur-fr",
            "--language", "FR",
            "--description", "Voix masculine posee.",
            "--text", "Bonjour, ceci est ma voix.",
            "--seed", "7",
            "--out-dir", str(tmp_path),
        ]
    )
    assert code == 0
    assert (tmp_path / "narrateur-fr.wav").read_bytes() == b"RIFF"
    sidecar = json.loads((tmp_path / "narrateur-fr.json").read_text(encoding="utf-8"))
    assert sidecar["reference_text"] == "Bonjour, ceci est ma voix."
    assert sidecar["languages"] == ["fr"]
    assert sidecar["source"]["revision"] == script.REVISION
    assert fakes["snapshot"] == {"repo_id": script.MODEL, "revision": script.REVISION}
    assert fakes["design"] == {
        "text": "Bonjour, ceci est ma voix.",
        "language": "French",
        "instruct": "Voix masculine posee.",
    }
    assert fakes["seed"] == 7


@pytest.mark.parametrize(
    "overrides",
    [["--voice-id", "bad id"], ["--language", "ar"], ["--text", "  "]],
)
def test_design_refuses_bad_arguments(tmp_path, fakes, overrides) -> None:
    base = {
        "--voice-id": "voice",
        "--language": "en",
        "--description": "Calm.",
        "--text": "Hello.",
        "--out-dir": str(tmp_path),
    }
    base[overrides[0]] = overrides[1]
    with pytest.raises(SystemExit):
        _load_script().main([item for pair in base.items() for item in pair])
    assert "design" not in fakes
