"""Render-engine strategy: Remotion (default) vs Manim, selected by settings.

The shared orchestrator (pipeline/production.py) drives the job lifecycle —
repair loop, voice, render, assemble, verify, visual review — and delegates the
four engine-specific steps to an ``Engine``:

    plan -> materialize -> generate_scenes -> validate_static

Everything downstream of ``materialize`` is identical between engines because
both write the same ``video_dir`` contract (segments_en.json / generate_voice_en.py
/ render_en.sh / assemble_en.sh).
"""
from __future__ import annotations

import ast
import hashlib
import json
import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable, Protocol

from video_api.config import Settings
from video_api.pipeline.llm import LLMClient
from video_api.pipeline.visual_review import SCENE_MIN_SCORE

logger = logging.getLogger(__name__)


class Engine(Protocol):
    name: str
    # The frame rate the engine actually writes, so verify can assert it. Manim
    # honors settings.manim_render_fps (60 = the -qh preset's own rate), Remotion
    # honors settings.render_fps.
    output_fps: float

    def generate_blueprint(
        self,
        prompt: str,
        theme: str | None,
        target: int | None,
        language: str = "en",
        production_context: dict[str, Any] | None = None,
        research_context: dict[str, Any] | None = None,
    ) -> Any: ...

    def repair_blueprint(
        self,
        prompt: str,
        previous: dict,
        hint: str,
        language: str = "en",
        production_context: dict[str, Any] | None = None,
        research_context: dict[str, Any] | None = None,
        target: int | None = None,
        keep_narration: bool = False,
    ) -> Any: ...

    def translate_blueprint(self, master: dict, language: str) -> Any: ...

    def materialize(self, blueprint: Any, workspace: Path) -> Path: ...

    def generate_scenes(
        self,
        blueprint: Any,
        video_dir: Path,
        on_scene_done: Callable[[str], None] | None = None,
    ) -> None: ...

    def validate_static(self, video_dir: Path) -> None: ...


class ManimEngine:
    name = "manim"

    def __init__(self, settings: Settings, llm: LLMClient):
        from video_api.pipeline.materialize import Materializer
        from video_api.pipeline.scene_coder import SceneCoder

        self.settings = settings
        # The final render passes --fps manim_render_fps on top of Manim's -qh preset
        # (60 by default = the preset's own rate, so the output is unchanged).
        self.output_fps = float(settings.manim_render_fps)
        self.llm = llm
        self.materializer = Materializer(settings)
        self.scene_coder = SceneCoder(settings)
        # scene_key -> (fingerprint of the scene coder input, validated code).
        # Lives for one job run: a repair attempt that leaves a scene's spec
        # untouched reuses its code, which also lets render_cache/ hit.
        self._code_cache: dict[str, tuple[str, str]] = {}

    def forget_scene_codes(self, scene_keys: set[str] | None = None) -> None:
        if scene_keys is None:
            self._code_cache.clear()
            return
        for key in scene_keys:
            self._code_cache.pop(key, None)

    def _scene_fingerprint(self, scene: Any, blueprint: Any) -> str:
        payload = {
            "model": self.scene_coder._model(),
            "context": self.scene_coder._build_scene_context(scene, blueprint),
        }
        encoded = json.dumps(payload, sort_keys=True, ensure_ascii=True, default=str)
        return hashlib.sha256(encoded.encode("utf-8")).hexdigest()

    def generate_blueprint(
        self,
        prompt: str,
        theme: str | None,
        target: int | None,
        language: str = "en",
        production_context: dict[str, Any] | None = None,
        research_context: dict[str, Any] | None = None,
    ) -> Any:
        return self.llm.generate_blueprint(
            prompt, theme, target, language, production_context, research_context
        )

    def repair_blueprint(
        self,
        prompt: str,
        previous: dict,
        hint: str,
        language: str = "en",
        production_context: dict[str, Any] | None = None,
        research_context: dict[str, Any] | None = None,
        target: int | None = None,
        keep_narration: bool = False,
    ) -> Any:
        return self.llm.repair_blueprint(
            prompt, previous, hint, language, target_duration_seconds=target, keep_narration=keep_narration
        )

    def translate_blueprint(self, master: dict, language: str) -> Any:
        return self.llm.translate_blueprint(master, language)

    def materialize(self, blueprint: Any, workspace: Path) -> Path:
        return self.materializer.materialize(blueprint, workspace)

    def generate_scenes(
        self,
        blueprint: Any,
        video_dir: Path,
        on_scene_done: Callable[[str], None] | None = None,
    ) -> None:
        scene_codes = self._generate_scene_codes(blueprint, video_dir, on_scene_done)
        if scene_codes:
            self.materializer.write_scene_codes(video_dir, blueprint, scene_codes)

    def validate_static(self, video_dir: Path) -> None:
        from video_api.pipeline.validate import validate_static_video_source

        validate_static_video_source(video_dir)

    def _generate_scene_codes(
        self,
        blueprint: Any,
        video_dir: Path,
        on_scene_done: Callable[[str], None] | None = None,
    ) -> dict[str, str]:
        """LLM Manim code per scene with repair loop + deterministic fallback.

        Each candidate is checked for security, syntax, undefined names and —
        unless disabled — proven to render via a single-scene smoke render. A
        scene that fails every attempt is omitted so the materializer uses its
        deterministic fallback template, guaranteeing the global render succeeds.
        """
        from video_api.pipeline.materialize import build_single_scene_module
        from video_api.pipeline.validate import (
            smoke_render_scene,
            validate_scene_ast_security,
            validate_scene_names,
        )

        if not self.settings.scene_coder_enabled:
            logger.info("scene_codegen.skip reason=deterministic_only (VIDEO_API_SCENE_CODER_ENABLED=0)")
            return {}
        if self.settings.fake_llm or not self.settings.openai_api_key:
            logger.info("scene_codegen.skip fake_llm=%s has_key=%s", self.settings.fake_llm, bool(self.settings.openai_api_key))
            return {}

        slug_module = blueprint.slug.replace("-", "_")
        # Scenes are independent: the LLM calls are I/O-bound, so a thread pool cuts
        # wall time by ~pool size. Smoke renders spawn a Manim process each (CPU
        # heavy), so they are gated to 2 at a time regardless of the LLM pool.
        smoke_gate = threading.Semaphore(2)

        def _code_one_scene(scene: Any) -> tuple[str, str | None]:
            fingerprint = self._scene_fingerprint(scene, blueprint)
            cached = self._code_cache.get(scene.key)
            if cached is not None and cached[0] == fingerprint:
                logger.info("scene_codegen.reuse scene=%s", scene.key)
                if on_scene_done is not None:
                    try:
                        on_scene_done(scene.key)
                    except Exception:
                        logger.exception("on_scene_done.failed scene=%s", scene.key)
                return scene.key, cached[1]
            prev_code = ""
            prev_error = ""
            for attempt in range(self.settings.scene_coder_attempts):
                code = ""
                try:
                    if attempt == 0:
                        code = self.scene_coder.generate(scene, blueprint)
                    else:
                        code = self.scene_coder.repair(scene, blueprint, prev_code, prev_error)
                    validate_scene_ast_security(code, scene.key)
                    ast.parse(code)
                    if self.settings.scene_coder_smoke_render:
                        module_source = build_single_scene_module(slug_module, code)
                        validate_scene_names(module_source, scene.key)
                        with smoke_gate:
                            smoke_render_scene(
                                video_dir,
                                scene.key,
                                module_source,
                                self.settings.scene_coder_smoke_timeout_seconds,
                            )
                    logger.info("scene_codegen.success scene=%s attempt=%d", scene.key, attempt)
                    self._code_cache[scene.key] = (fingerprint, code)
                    if on_scene_done is not None:
                        try:
                            on_scene_done(scene.key)
                        except Exception:
                            # A misbehaving progress callback must not break the
                            # scene coder. Log once and keep going.
                            logger.exception("on_scene_done.failed scene=%s", scene.key)
                    return scene.key, code
                except Exception as exc:
                    prev_error = str(exc)
                    prev_code = code
                    logger.warning("scene_codegen.attempt_failed scene=%s attempt=%d error=%s", scene.key, attempt, exc)
            logger.warning(
                "scene_codegen.fallback scene=%s using deterministic template after %d attempts",
                scene.key,
                self.settings.scene_coder_attempts,
            )
            if on_scene_done is not None:
                try:
                    on_scene_done(scene.key)  # count the scene even if it fell back
                except Exception:
                    logger.exception("on_scene_done.failed scene=%s", scene.key)
            return scene.key, None

        with ThreadPoolExecutor(max_workers=self.settings.llm_parallel) as pool:
            results = list(pool.map(_code_one_scene, blueprint.scenes))
        scene_codes = {key: code for key, code in results if code is not None}
        logger.info(
            "scene_codegen.done total=%d llm=%d fallback=%d",
            len(blueprint.scenes),
            len(scene_codes),
            len(blueprint.scenes) - len(scene_codes),
        )
        return scene_codes


class RemotionEngine:
    name = "remotion"

    def __init__(self, settings: Settings, llm: LLMClient):
        from video_api.pipeline.remotion_materialize import RemotionMaterializer
        from video_api.pipeline.remotion_scene_coder import RemotionSceneCoder

        self.settings = settings
        self.llm = llm
        self.materializer = RemotionMaterializer(settings)
        self.scene_coder = RemotionSceneCoder(settings)
        # Remotion renders at the configured frame rate (default 30).
        self.output_fps = float(settings.render_fps)

    def forget_scene_codes(self, scene_keys: set[str] | None = None) -> None:
        # Validated Custom TSX is reused across repair attempts while the
        # scene's coder input is unchanged; see RemotionSceneCoder.
        self.scene_coder.forget(scene_keys)

    def generate_blueprint(
        self,
        prompt: str,
        theme: str | None,
        target: int | None,
        language: str = "en",
        production_context: dict[str, Any] | None = None,
        research_context: dict[str, Any] | None = None,
    ) -> Any:
        return self.llm.generate_remotion_blueprint(
            prompt, theme, target, language, production_context, research_context
        )

    def repair_blueprint(
        self,
        prompt: str,
        previous: dict,
        hint: str,
        language: str = "en",
        production_context: dict[str, Any] | None = None,
        research_context: dict[str, Any] | None = None,
        target: int | None = None,
        keep_narration: bool = False,
    ) -> Any:
        return self.llm.repair_remotion_blueprint(
            prompt,
            previous,
            hint,
            language,
            production_context=production_context,
            research_context=research_context,
            target_duration_seconds=target,
            keep_narration=keep_narration,
        )

    def translate_blueprint(self, master: dict, language: str) -> Any:
        return self.llm.translate_remotion_blueprint(master, language)

    def repair_scenes(self, blueprint_data: dict, review: Any, language: str = "en") -> Any | None:
        """Scene-level repair after a failed visual review: rewrite ONLY the
        flagged scenes (review feedback in context), keeping every clean scene's
        narration — so the TTS cache skips them on the re-run. Returns None when
        no scene is identifiable (caller falls back to the global repair)."""
        from video_api.schemas import RemotionBlueprint

        feedback: dict[str, list[str]] = {}
        for issue in getattr(review, "issues", []) or []:
            if issue.severity in ("blocker", "major") and issue.scene_key != "unknown":
                line = f"[{issue.severity}] {issue.dimension}: {issue.message}"
                if issue.suggestion:
                    line += f" Suggestion: {issue.suggestion}"
                feedback.setdefault(issue.scene_key, []).append(line)
        for score in getattr(review, "scene_scores", []) or []:
            if score.score < SCENE_MIN_SCORE and score.scene_key not in feedback:
                feedback[score.scene_key] = [
                    f"scene scored {score.score:.0f}/100 — the visual does not carry the narration; "
                    "make the props concrete and topic-specific"
                ]
        blueprint = RemotionBlueprint.model_validate(blueprint_data)
        valid_keys = {scene.key for scene in blueprint.scenes}
        feedback = {key: lines for key, lines in feedback.items() if key in valid_keys}
        if not feedback:
            return None
        logger.info("engine.repair_scenes scenes=%s", ",".join(sorted(feedback)))
        return self.llm.rewrite_remotion_scenes(
            blueprint, {key: " ".join(lines) for key, lines in feedback.items()}, language
        )

    def materialize(self, blueprint: Any, workspace: Path) -> Path:
        return self.materializer.materialize(blueprint, workspace)

    def generate_scenes(
        self,
        blueprint: Any,
        video_dir: Path,
        on_scene_done: Callable[[str], None] | None = None,
    ) -> None:
        # Remotion currently generates every custom scene inside the coder
        # helper; if the helper doesn't accept a callback yet, we bump the
        # counter after the whole batch. Refining this to per-scene bumps is a
        # follow-up on the Remotion side.
        self.scene_coder.generate_custom_scenes(blueprint, video_dir, self.materializer)
        if on_scene_done is not None:
            for scene in getattr(blueprint, "scenes", []) or []:
                try:
                    on_scene_done(scene.key)
                except Exception:
                    logger.exception("on_scene_done.failed scene=%s", getattr(scene, "key", "?"))

    def validate_static(self, video_dir: Path) -> None:
        from video_api.pipeline.remotion_materialize import validate_remotion_video_source

        validate_remotion_video_source(video_dir)


def make_engine(settings: Settings, llm: LLMClient) -> Engine:
    engine = (settings.render_engine or "remotion").strip().lower()
    if engine == "manim":
        logger.info("engine.select engine=manim")
        return ManimEngine(settings, llm)
    if engine != "remotion":
        logger.warning("engine.unknown engine=%s falling back to remotion", engine)
    logger.info("engine.select engine=remotion")
    return RemotionEngine(settings, llm)
