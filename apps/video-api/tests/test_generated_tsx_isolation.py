"""Generated TSX: static guard bypasses and secret-free subprocess env."""
from __future__ import annotations

import subprocess

import pytest

import video_api.pipeline.remotion_scene_coder as coder

_OK = "import React from 'react';\nexport const SceneX: React.FC<any> = () => <div>hi</div>;\n"


def test_clean_scene_passes() -> None:
    coder._validate_static(_OK, "SceneX")


@pytest.mark.parametrize(
    "snippet",
    [
        'const a = "TCP window.size grows";',
        'const a = "sliding window, size 4";',
        "const x = <span>Grow the window.</span>;",
        'const a = "def f(self):\\n    self.x = 1";',
        "const x = <p>Read the document, then sign</p>;",
        "const x = <div>{/* summarise the document. */}</div>;",
        'const a = "Function(x) maps inputs";',
        "const x = <p>A process is {n} running</p>;",
        'const a = "A process is born"; // the process continues',
        "const a = `window ${n} document`;",
        "const x = <p>Don't stop</p>;",
    ],
)
def test_legitimate_text_is_not_rejected(snippet: str) -> None:
    coder._validate_static(_OK + snippet + "\n", "SceneX")


@pytest.mark.parametrize(
    "snippet",
    [
        "const g = globalThis;",
        "globalThis['fe' + 'tch']('x');",
        "window.location = 'x';",
        "const w = window;",
        "self.postMessage(1);",
        "document.body.innerHTML = 'x';",
        "const f = (() => {}).constructor.constructor('return 1')();",
        "const f = Function('return 1');",
        "const m = import.meta.url;",
        "navigator.sendBeacon('u', 'd');",
        "localStorage.setItem('a', 'b');",
        "new XMLHttpRequest();",
        "new WebSocket('ws://x');",
        'window["fe" + "tch"]("x");',
        "const t = `${window['a']}`;",
        "const t = `a ${ {b: 1}.b } ${globalThis.z}`;",
        "process.env.OPENAI_API_KEY;",
        "const ok = a > window['x'] < b;",
    ],
)
def test_bypass_is_rejected(snippet: str) -> None:
    with pytest.raises(ValueError):
        coder._validate_static(_OK + snippet + "\n", "SceneX")


def test_tsc_and_still_subprocesses_get_no_secrets(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "sk-fake")
    monkeypatch.setenv("VIDEO_API_DATABASE_URL", "postgres://u:p@db/x")
    seen: list[dict] = []

    def fake_run(*args, **kwargs):
        seen.append(kwargs["env"])
        return subprocess.CompletedProcess(args, 0, "", "")

    monkeypatch.setattr(coder.subprocess, "run", fake_run)
    coder._run(["npx", "tsc"], tmp_path, 5, "tsc")
    assert seen and "OPENAI_API_KEY" not in seen[0] and "VIDEO_API_DATABASE_URL" not in seen[0]
    assert "PATH" in seen[0]


def test_render_script_strips_secrets_before_remotion(tmp_path) -> None:
    from video_api.pipeline.manim_render import _SECRET_NAME_PARTS

    pattern = "|".join(f"*{part}*" for part in _SECRET_NAME_PARTS)
    loop = f'for name in $(compgen -e); do case "$(printf %s "$name" | tr a-z A-Z)" in {pattern}) unset "$name" ;; esac; done; env'
    out = subprocess.run(
        ["bash", "-c", loop],
        env={"PATH": "/usr/bin:/bin", "OPENAI_API_KEY": "sk-fake", "REMOTION_CONCURRENCY": "4"},
        capture_output=True, text=True, check=True,
    ).stdout
    assert "OPENAI_API_KEY" not in out and "REMOTION_CONCURRENCY=4" in out
