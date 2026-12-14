import { beat } from "./anim";

/**
 * Cue-driven camera, shared by FigureScene (zoom onto a region of a figure) and
 * the palette scenes (zoom onto the element the narration has just reached).
 *
 * A camera is `translate(x, y) scale(s)` applied about the top-left corner of a
 * W x H viewport. Keyframes sit on narration cues and are eased over
 * [at - half, at + half]; everything derives from the scene progress p, so a
 * frame renders the same in any order.
 */

export type Cam = { s: number; x: number; y: number };
/** [x, y, w, h] */
export type Rect = [number, number, number, number];
export type CamKey = { at: number; cam: Cam };

export const WIDE: Cam = { s: 1, x: 0, y: 0 };

const clamp = (v: number, lo: number, hi: number): number => Math.max(lo, Math.min(hi, v));
const lerp = (a: number, b: number, t: number): number => a + (b - a) * t;

/** Frames `box` ([x, y, w, h] as fractions of the W x H viewport): the box fills
 * `fill` of the viewport, the zoom stays in [1, maxZoom], and the view never
 * leaves the viewport (no empty margin is ever shown). */
export const focusOn = ([bx, by, bw, bh]: Rect, W: number, H: number, maxZoom = 2.4, fill = 0.78): Cam => {
  const s = clamp(Math.min(fill / Math.max(bw, 0.01), fill / Math.max(bh, 0.01)), 1, maxZoom);
  const cx = (bx + bw / 2) * W;
  const cy = (by + bh / 2) * H;
  return {
    s,
    x: clamp(W / 2 - cx * s, W - W * s, 0),
    y: clamp(H / 2 - cy * s, H - H * s, 0),
  };
};

/** Camera at progress p, starting from `from`: each keyframe is eased in over [at - half, at + half]. */
export const cameraAt = (p: number, keys: CamKey[], half: number, from: Cam = WIDE): Cam => {
  let cam = from;
  for (const k of keys) {
    const a = beat(p, k.at - half, k.at + half);
    cam = { s: lerp(cam.s, k.cam.s, a), x: lerp(cam.x, k.cam.x, a), y: lerp(cam.y, k.cam.y, a) };
  }
  return cam;
};

export const camTransform = (cam: Cam): string => `translate(${cam.x}px, ${cam.y}px) scale(${cam.s})`;

/** FigureScene's half-width of a camera move, in scene progress: 12 frames,
 * but never less than 1.5 % nor more than 5 % of the scene. */
export const camHalf = (dur: number): number => clamp(12 / dur, 0.015, 0.05);

/** Half-width of a palette-scene camera move, in scene progress: a 0.8 s move
 * whatever the scene length (at most 10 % of a very short scene). */
export const moveHalf = (dur: number, fps: number): number => Math.min(0.05, (0.4 * fps) / Math.max(1, dur));

export const unionRect = (a: Rect, b: Rect): Rect => {
  const x = Math.min(a[0], b[0]);
  const y = Math.min(a[1], b[1]);
  return [x, y, Math.max(a[0] + a[2], b[0] + b[2]) - x, Math.max(a[1] + a[3], b[1] + b[3]) - y];
};

/** A moment of the scene worth framing (or a box that may be on screen from
 * `at` on): `rect` in frame px, `at` in scene progress. */
export type Shot = { at: number; rect: Rect };
export type Stage = { width: number; top: number; bottom: number };

// Pacing, in seconds: shots closer than MERGE share one framing (no jitter),
// a framing held longer than SPLIT pulls back to the wide shot halfway, and
// the scene ends on the wide shot.
const MERGE = 4;
const SPLIT = 10;
const RETURN_AFTER = 6;
const MIN_HOLD = 2;
const END_MARGIN = 1.2;
// Framing: the subject spans ~0.42 of the width (at most 0.62 of the height),
// keeps MARGIN screen px free around it, and a zoom below MIN_ZOOM is not worth
// a camera move.
const FILL_W = 0.42;
const FILL_H = 0.62;
const MIN_ZOOM = 1.12;
const MARGIN = 14;
// Wide shot: the final content spans ~0.86 of the width or ~0.72 of the band's
// height, enlarged at most BASE_MAX; below BASE_MIN it is left at its own size.
const BASE_FILL_W = 0.86;
const BASE_FILL_H = 0.72;
const BASE_MAX = 1.7;
const BASE_MIN = 1.05;

const inside = (r: Rect, w: Rect, m: number): boolean =>
  r[0] >= w[0] + m && r[1] >= w[1] + m && r[0] + r[2] <= w[0] + w[2] - m && r[1] + r[3] <= w[1] + w[3] - m;
const meets = (r: Rect, w: Rect): boolean => r[0] < w[0] + w[2] && r[0] + r[2] > w[0] && r[1] < w[1] + w[3] && r[1] + r[3] > w[1];

/** The scene's wide shot: the union of every box (its final content), centred
 * in the band and enlarged so a sparse scene still fills it. Content that
 * already spans the band keeps the identity camera (WIDE). */
export const baseShot = (boxes: Rect[], stage: Stage): Cam => {
  if (boxes.length === 0) return WIDE;
  const u = boxes.reduce(unionRect);
  const W = stage.width;
  const H = stage.bottom - stage.top;
  const s = Math.min((BASE_FILL_W * W) / Math.max(1, u[2]), (BASE_FILL_H * H) / Math.max(1, u[3]), BASE_MAX);
  if (!(s >= BASE_MIN)) return WIDE;
  return { s, x: W / 2 - s * (u[0] + u[2] / 2), y: H / 2 - s * (u[1] + u[3] / 2 - stage.top) };
};

/**
 * Camera on `subject`, centred in the stage band (the view may run past the
 * band: it only shows more background). No box of `boxes` is ever cut by the
 * frame: a box the frame would cross joins the subject when a useful zoom
 * remains, otherwise the zoom changes until it is clearly in or out. A
 * framing zooms at least MIN_ZOOM past the wide shot `base`; no acceptable
 * framing: `base`.
 */
export const frameSubject = (subject: Rect, boxes: Rect[], stage: Stage, maxZoom: number, base: Cam = WIDE): Cam => {
  const W = stage.width;
  const H = stage.bottom - stage.top;
  const lo = MIN_ZOOM * base.s;
  const steps: number[] = [];
  for (let k = 0; lo + 0.04 * k <= maxZoom + 1e-9; k++) steps.push(Math.min(maxZoom, lo + 0.04 * k));
  if (steps.length === 0) return base;
  let subj = subject;
  for (let pass = 0; pass < 4; pass++) {
    const cx = subj[0] + subj[2] / 2;
    const cy = subj[1] + subj[3] / 2;
    const view = (s: number): Rect => [cx - W / (2 * s), cy - H / (2 * s), W / s, H / s];
    const cut = (s: number): Rect[] => boxes.filter((b) => meets(b, view(s)) && !inside(b, view(s), MARGIN / s));
    const s0 = clamp(Math.min((FILL_W * W) / Math.max(1, subj[2]), (FILL_H * H) / Math.max(1, subj[3])), lo, maxZoom);
    const order = [...steps].sort((a, b) => Math.abs(Math.log(a / s0)) - Math.abs(Math.log(b / s0)));
    const s = order.find((z) => inside(subj, view(z), MARGIN / z) && cut(z).length === 0);
    if (s !== undefined) return { s, x: W / 2 - s * cx, y: H / 2 - s * (cy - stage.top) };
    const extra = cut(s0);
    if (extra.length === 0) break;
    subj = extra.reduce(unionRect, subj);
  }
  return base;
};

/**
 * Keyframes that follow the narration across a scene's stage band: one
 * framing per shot (see frameSubject; `boxes` are every text/box element with
 * the moment it appears, so none is cut while a framing holds), a return to
 * the wide shot `base` before the end. Fewer than two shots: no keyframes, the
 * scene stays on the wide shot without any parasitic motion.
 */
export const followShots = (shots: Shot[], boxes: Shot[], dur: number, fps: number, stage: Stage, maxZoom: number, base: Cam = WIDE): CamKey[] => {
  const valid = shots.filter((s) => Number.isFinite(s.at)).sort((a, b) => a.at - b.at);
  if (valid.length < 2) return [];
  const sec = fps / Math.max(1, dur);
  const groups: Shot[] = [];
  for (const s of valid) {
    const last = groups[groups.length - 1];
    if (last && (s.at - last.at) / sec < MERGE) last.rect = unionRect(last.rect, s.rect);
    else groups.push({ at: s.at, rect: [...s.rect] as Rect });
  }
  const times: { at: number; group?: Shot }[] = [];
  groups.forEach((g, i) => {
    times.push({ at: g.at, group: g });
    const next = groups[i + 1];
    if (next && (next.at - g.at) / sec > SPLIT) times.push({ at: (g.at + next.at) / 2 });
  });
  const lastAt = times[times.length - 1].at;
  const back = Math.min(lastAt + RETURN_AFTER * sec, 1 - END_MARGIN * sec);
  // Too little time left to read the last framing: pull back as it appears.
  if ((back - lastAt) / sec < MIN_HOLD) times[times.length - 1] = { at: lastAt };
  else times.push({ at: back });
  return times.map((t, i) => {
    if (!t.group) return { at: t.at, cam: base };
    // Every box on screen before the camera moves again must stay whole.
    const until = times[i + 1]?.at ?? 2;
    const shown = boxes.filter((b) => b.at < until).map((b) => b.rect);
    return { at: t.at, cam: frameSubject(t.group.rect, shown, stage, maxZoom, base) };
  });
};
