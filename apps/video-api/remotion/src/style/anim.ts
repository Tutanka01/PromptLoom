import { interpolate } from "remotion";

/**
 * Beat/cue animation helpers, ported from the reference sync grammar
 * (`begin_sync` / `play_until` / `hold_until`). A scene's narration drives a
 * normalized progress p in [0, 1]; visual beats complete at cue ratios.
 */

export type Easing = "smooth" | "linear";

const smooth = (t: number): number =>
  // Manim's default smooth() = 3t^2 - 2t^3 (smoothstep)
  t * t * (3 - 2 * t);

/** 0 -> 1 across [from, to], clamped. Windows are built from narration cues
 * and can collapse (a cue near the end of the scene): an empty or reversed
 * window is a step at `from` instead of the Remotion error "inputRange must be
 * strictly monotonically increasing", which fails the whole render. A
 * non-finite bound (a missing cue) still throws, so the bug gets repaired. */
const ramp = (p: number, from: number, to: number): number =>
  !(Number.isFinite(from) && Number.isFinite(to) && to <= from)
    ? interpolate(p, [from, to], [0, 1], { extrapolateLeft: "clamp", extrapolateRight: "clamp" })
    : p >= from
      ? 1
      : 0;

/**
 * Progress of a beat that animates over the window [from, to] of scene
 * progress, completing exactly at the cue `to` — mirroring play_until(to).
 */
export const beat = (
  p: number,
  from: number,
  to: number,
  ease: Easing = "smooth",
): number => {
  const raw = ramp(p, from, to);
  return ease === "smooth" ? smooth(raw) : raw;
};

/** Fade-in opacity for an element appearing across [from, to]. */
export const appear = (p: number, from: number, to: number): number => beat(p, from, to);

/** Dim from 1 → DIM at cue `at`, optionally restoring to 1 at `until`. */
export const dimAt = (
  p: number,
  at: number,
  dim: number,
  until?: number,
): number => {
  if (until !== undefined && p >= until) {
    return dim + (1 - dim) * ramp(p, until - 0.04, until);
  }
  return 1 + (dim - 1) * ramp(p, at - 0.06, at);
};

/** Fade-out at the very end of the scene (the trailing 0.7s FadeOut). */
export const tailFade = (p: number, start = 0.97): number =>
  1 - ramp(p, start, 1);

/**
 * Narration-synced cue for item i. `cues` comes from props (resolved by the
 * pipeline from the word-level alignment of the TTS audio); `null` means the
 * anchor wasn't matched, so the item keeps the scene's default ratio.
 */
export const cueOr = (
  cues: (number | null)[] | undefined,
  i: number,
  fallback: number,
): number => cues?.[i] ?? fallback;

/** Last resolved cue — "finish this animation by the time that is spoken". */
export const lastCue = (
  cues: (number | null)[] | undefined,
  fallback: number,
): number => {
  if (!cues) return fallback;
  for (let i = cues.length - 1; i >= 0; i--) {
    const c = cues[i];
    if (c !== null && c !== undefined) return c;
  }
  return fallback;
};
