import React from "react";
import { AbsoluteFill, Img, Loop, OffthreadVideo, interpolate, spring, staticFile, useCurrentFrame, useVideoConfig } from "remotion";
import { AmbientBackground } from "../../catalog/AmbientBackground";
import { MathFormula } from "../../catalog/MathFormula";
import { CodeBlock } from "../../catalog/CodeBlock";
import { Plot } from "../../catalog/Plot";
import { TextReveal, BlurReveal } from "../../catalog/text";
import { MemoryGrid, type MemoryCell } from "../../catalog/MemoryGrid";
import { FlowToken } from "../../catalog/FlowToken";
import { BarChart, type Bar, type BarSeries } from "../../catalog/BarChart";
import { Counter } from "../../catalog/Counter";
import { Icon } from "../../catalog/Icon";
import { Arrow, Caption, Card, FitText, Terminal, TITLE_STAGE_TOP, TitleBar, Zone } from "../../components/primitives";
import { fitText, fitTogether, measureText } from "../../style/fit";
import { alpha, colors, fonts, fontSize, HEIGHT, mu, mx, my, ON_DARK, PX_PER_UNIT, shadows, WIDTH } from "../../style/tokens";
import { appear, beat, cueOr, dimAt, lastCue } from "../../style/anim";

/**
 * Data-driven STEM scene templates. Each reads plain props (no code) so a
 * blueprint produced by the LLM — or a deterministic builder — can render a real
 * video by *composing the tested library*. `dur` is the scene's length in
 * frames (injected by MainComposition); beats are driven off p = frame / dur.
 *
 * Beat/cue helpers come from `style/anim` (smoothstep easing, shared with the
 * Custom-scene barrel). Each scene fades its content IN at the start and OUT
 * near the end; the composition's persistent AmbientBackground shows through the
 * dip, so scenes cross-dissolve over a continuous background.
 *
 * `cues` (optional) holds narration-synced reveal ratios per visual item,
 * resolved by the pipeline from the word-level alignment of the TTS audio
 * (pipeline/beats.py). `null` entries fall back to the default even spacing.
 */

type Base = { dur: number; accent?: string; title?: string; caption?: string; cues?: (number | null)[] };

const useP = (dur: number) => {
  const frame = useCurrentFrame();
  const { fps } = useVideoConfig();
  // Animation windows are written as fractions of the scene (p units), which
  // made a 0.1 fade last 6-7 s in a one-minute scene: the item sat nearly
  // invisible and the frame read as empty. `w(frac, maxSeconds)` keeps the
  // fraction for short scenes and caps it in seconds for long ones.
  const w = (frac: number, maxSeconds = 0.7): number => Math.min(frac, (maxSeconds * fps) / Math.max(1, dur));
  return { frame, p: frame / dur, w };
};

// The vertical band free for a scene's content, in px: below the title bar and
// above the caption line (or the bottom margin when the scene has no caption).
// Content laid out inside it can never collide with either.
const STAGE_TOP = TITLE_STAGE_TOP;
const stageBottom = (caption?: string): number => (caption ? 912 : 1000);
// The same band in Manim units (y-up), for scenes placed with mx/my.
const stageTopU = (): number => (HEIGHT / 2 - STAGE_TOP) / PX_PER_UNIT;
const stageBottomU = (caption?: string): number => (HEIGHT / 2 - stageBottom(caption)) / PX_PER_UNIT;
// The scene-to-scene envelope (fade/slide/wipe in and out) is owned by the
// composition's SceneFrame — scenes only animate their own content.

/**
 * Common frame of a palette scene: background, title, caption.
 *
 * `reveal0` is the scene progress at which the scene's FIRST visual appears
 * (usually its first narration cue). Until then the title holds the frame as a
 * large centred card and glides to its compact place as the visual arrives, so
 * a scene never opens on an empty stage while the narrator introduces it.
 */
const Shell: React.FC<Base & { children: React.ReactNode; accentDefault?: string; reveal0?: number }> = ({
  dur,
  accent,
  title,
  caption,
  children,
  accentDefault = colors.user,
  reveal0 = 0,
}) => {
  const { p, w } = useP(dur);
  const ac = accent ?? accentDefault;
  return (
    <AbsoluteFill>
      <AmbientBackground accent={ac} />
      {title ? <TitleBar label={title} accent={ac} opacity={appear(p, 0, Math.min(0.04, 12 / dur))} heroUntil={Math.round(Math.max(0, reveal0) * dur)} /> : null}
      {children}
      {caption ? (
        <Caption x={0} y={-3.1} label={caption} color={colors.muted} size={fontSize.caption + 2} opacity={appear(p, 0.55, 0.55 + w(0.13))} width={14} />
      ) : null}
    </AbsoluteFill>
  );
};

/** Big title + subtitle. Use to open a video or a section. */
export const TitleScene: React.FC<Base & { subtitle?: string }> = ({ dur, accent, title = "", subtitle }) => {
  const { frame, p, w } = useP(dur);
  return (
    <AbsoluteFill style={{ alignItems: "center", justifyContent: "center" }}>
      <AmbientBackground accent={accent ?? colors.purple} />
      <div style={{ display: "flex", flexDirection: "column", alignItems: "center", gap: 30 }}>
        <TextReveal text={title} fontSize={84} color={colors.text} staggerDelay={4} />
        {subtitle ? (
          <div style={{ opacity: appear(p, w(0.25, 2.5), w(0.25, 2.5) + w(0.15)) }}>
            <BlurReveal text={subtitle} fontSize={40} color={colors.muted} delay={Math.round(w(0.25, 2.5) * dur)} />
          </div>
        ) : null}
      </div>
      <div style={{ position: "absolute", bottom: 120, width: 280, height: 4, borderRadius: 2, background: accent ?? colors.purple, opacity: interpolate(frame, [0, 20], [0, 0.8], { extrapolateRight: "clamp" }) }} />
    </AbsoluteFill>
  );
};

/** Title + staggered bullet points. Use for definitions, properties, steps.
 *
 * With icons (at least half the bullets), the layout is asymmetric: the list
 * on one side, and on the other a large "focus" medallion showing the icon of
 * the bullet being spoken, with a step counter — the frame is used in full and
 * the eye always has one big shape to follow. Without icons, a single centred
 * column. Both mirror in RTL (flex rows follow the inherited direction). */
export const BulletScene: React.FC<Base & { bullets: string[]; icons?: (string | null)[] }> = ({ dur, accent, title, caption, cues, bullets, icons }) => {
  const { p, w } = useP(dur);
  const ac = accent ?? colors.user;
  const items = bullets.slice(0, 6);
  const starts = items.map((_, i) => cueOr(cues, i, 0.12 + i * 0.12));
  const withIcon = items.filter((_, i) => icons?.[i]).length;
  const split = withIcon > 0 && withIcon * 2 >= items.length;
  // One size for the whole list: the largest at which every bullet fits.
  const textW = split ? 1000 : 1480;
  const fit = fitTogether(items, { width: textW, maxLines: split ? 3 : 2, max: split ? 50 : 54, min: 34, weight: 500 });
  const size = fit.fontSize;
  const lineH = size * 1.25;
  const markSize = Math.round(size * 0.9);
  const bottom = stageBottom(caption);
  // The bullet currently being spoken (the last one whose cue has passed).
  let active = 0;
  starts.forEach((s, i) => {
    if (p >= s) active = i;
  });
  const list = (
    <div style={{ display: "flex", flexDirection: "column", gap: split ? 38 : 42, ...(split ? { width: textW + markSize + 26 } : { maxWidth: textW + markSize + 26 }), flexShrink: 0 }}>
      {items.map((b, i, arr) => {
        const start = starts[i];
        const enter = appear(p, start, start + w(0.1));
        // Focus the bullet currently being spoken: once the NEXT bullet
        // appears, gently dim this one so attention follows the narration
        // while the whole list stays readable. The last bullet stays bright.
        const isLast = i === arr.length - 1;
        const focus = isLast ? 1 : dimAt(p, cueOr(cues, i + 1, start + 0.12), 0.55);
        const icon = icons?.[i];
        return (
          <div key={i} style={{ display: "flex", alignItems: "flex-start", gap: 26, opacity: enter * focus, transform: `translateX(${interpolate(enter, [0, 1], [-34, 0])}px)` }}>
            {icon ? (
              <div style={{ marginTop: (lineH - markSize) / 2, flexShrink: 0, display: "flex" }}>
                <Icon name={icon} size={markSize} color={ac} />
              </div>
            ) : (
              <div style={{ width: 18, height: 18, marginTop: (lineH - 18) / 2, marginInline: (markSize - 18) / 2, borderRadius: 4, background: ac, flexShrink: 0, transform: "rotate(45deg)" }} />
            )}
            <span style={{ color: colors.text, fontFamily: fonts.sans, fontSize: size, lineHeight: 1.25, fontWeight: 500, textWrap: "pretty" }}>{b}</span>
          </div>
        );
      })}
    </div>
  );
  const medallion = 400;
  const panel = split ? (
    <div style={{ width: 520, display: "flex", flexDirection: "column", alignItems: "center", gap: 34, opacity: appear(p, starts[0], starts[0] + w(0.1)) }}>
      <div
        style={{
          position: "relative",
          width: medallion,
          height: medallion,
          borderRadius: "50%",
          background: `radial-gradient(circle at 50% 40%, ${alpha(ac, 0.2)}, ${alpha(ac, 0.05)} 70%)`,
          border: `3px solid ${alpha(ac, 0.55)}`,
          boxShadow: shadows.card,
        }}
      >
        {items.map((_, i) => {
          const icon = icons?.[i];
          if (!icon) return null;
          // Cross-fade between the icons of consecutive bullets.
          const on = appear(p, starts[i], starts[i] + w(0.06)) * (i + 1 < items.length ? 1 - appear(p, starts[i + 1], starts[i + 1] + w(0.06)) : 1);
          if (on <= 0.001) return null;
          return (
            <div key={i} style={{ position: "absolute", inset: 0, display: "flex", alignItems: "center", justifyContent: "center", opacity: on, transform: `scale(${0.86 + 0.14 * on})` }}>
              <Icon name={icon} size={medallion * 0.46} color={ac} />
            </div>
          );
        })}
      </div>
      <div style={{ display: "flex", gap: 14, alignItems: "center" }}>
        {items.map((_, i) => (
          <div key={i} style={{ width: i === active ? 44 : 14, height: 14, borderRadius: 7, background: i <= active ? ac : colors.edge, opacity: i === active ? 1 : 0.7 }} />
        ))}
      </div>
    </div>
  ) : null;
  return (
    <Shell dur={dur} accent={ac} title={title} caption={caption} reveal0={starts[0]}>
      <div style={{ position: "absolute", left: 0, width: WIDTH, top: STAGE_TOP, height: bottom - STAGE_TOP, display: "flex", alignItems: "center", justifyContent: "center", gap: split ? 110 : 0 }}>
        {list}
        {panel}
      </div>
    </Shell>
  );
};

/** Rough printed width of a TeX string, in ems: commands count as one glyph,
 * grouping/sub-superscript syntax as nothing. KaTeX output can't be measured
 * before it is laid out, so formula sizes are bounded from this estimate. */
const texWidthEm = (tex: string): number => {
  const glyphs = tex
    .replace(/\\(left|right|big|Big|bigg|Bigg)\b/g, "")
    .replace(/\\(frac|dfrac|tfrac)\b/g, "")
    .replace(/\\[a-zA-Z]+/g, "x")
    .replace(/[{}^_\\$&]/g, "")
    .replace(/\s+/g, "").length;
  // Fractions stack their parts: count the wider half only, roughly.
  const fracs = (tex.match(/\\(d|t)?frac/g) ?? []).length;
  return Math.max(4, glyphs * 0.62 - fracs * 1.2);
};

/** Largest formula size <= `max` that keeps the TeX within `width` px. */
const texFontSize = (tex: string, max: number, width: number, min = 34): number =>
  Math.max(min, Math.min(max, Math.floor(width / texWidthEm(tex))));

/** Rough rendered height of display TeX, in ems: fractions and big operators
 * with limits stack above and below the baseline. */
const texHeightEm = (tex: string): number =>
  1.3 +
  (/\\(d|t)?frac/.test(tex) ? 1.3 : 0) +
  (/\\(sum|prod|int|oint|bigcup|bigcap|lim|max|min|sup|inf)\b\s*[_^]/.test(tex) ? 1.0 : 0) +
  (/[_^]/.test(tex) ? 0.2 : 0);

/** Title + up to 3 LaTeX formulas stepping in. Use for math/derivations. */
export const FormulaScene: React.FC<Base & { formulas: string[] }> = ({ dur, accent, title, caption, cues, formulas }) => {
  const { p, w } = useP(dur);
  const list = formulas.slice(0, 3);
  const bottom = stageBottom(caption);
  const starts = list.map((_, i) => cueOr(cues, i, 0.12 + i * 0.2));
  // Room per line shrinks with the number of lines (display math is tall), and
  // the whole stack must fit the stage height.
  const gap = 56;
  const stackEm = list.reduce((sum, tex) => sum + texHeightEm(tex), 0) || 1;
  const byHeight = Math.floor((bottom - STAGE_TOP - 40 - gap * Math.max(0, list.length - 1)) / stackEm);
  const lineMax = Math.min(list.length === 1 ? 96 : list.length === 2 ? 80 : 66, byHeight);
  return (
    <Shell dur={dur} accent={accent ?? colors.kernel} title={title} caption={caption} accentDefault={colors.kernel} reveal0={starts[0] ?? 0.12}>
      {/* KaTeX puts a 1em margin above and below each display formula; the
          stack's spacing is the explicit gap instead. */}
      <style>{".pl-formula .katex-display{margin:0}"}</style>
      <div className="pl-formula" style={{ position: "absolute", left: 0, width: WIDTH, top: STAGE_TOP, height: bottom - STAGE_TOP, display: "flex", flexDirection: "column", alignItems: "center", justifyContent: "center", gap }}>
        {list.map((tex, i, arr) => {
          const start = starts[i];
          const enter = appear(p, start, start + w(0.12));
          // Dim each derivation step once the next one appears; the final line
          // (the result) stays bright — classic focus/dim for a derivation.
          const isLast = i === arr.length - 1;
          const focus = isLast ? 1 : dimAt(p, cueOr(cues, i + 1, 0.12 + (i + 1) * 0.2), 0.5);
          return (
            <div key={i} style={{ opacity: enter * focus, maxWidth: WIDTH - 160 }}>
              <MathFormula tex={tex} fontSize={texFontSize(tex, lineMax, WIDTH - 200, Math.min(34, lineMax))} color={isLast ? (accent ?? colors.kernel) : colors.text} delay={Math.round(start * dur)} />
            </div>
          );
        })}
      </div>
    </Shell>
  );
};

/** Title + syntax-highlighted code revealed line by line. Use for CS/algorithms. */
export const CodeScene: React.FC<Base & { code: string; lang?: string; codeTitle?: string }> = ({ dur, accent, title, caption, cues, code, lang = "python", codeTitle }) => {
  const startP = cueOr(cues, 0, 0.12);
  const bottom = stageBottom(caption);
  // Code never wraps (whitespace: pre): size it so the longest line fits the
  // frame width and every line fits the stage height.
  const lines = code.replace(/\n+$/, "").split("\n");
  const longest = lines.reduce((a, b) => (b.length > a.length ? b : a), "");
  const perChar = measureText("M", 100, 400, fonts.mono) / 100 || 0.6;
  const byWidth = (WIDTH - 260) / Math.max(1, longest.replace(/\t/g, "    ").length * perChar);
  const byHeight = (bottom - STAGE_TOP - 120) / Math.max(1, lines.length * 1.55);
  const size = Math.floor(Math.max(20, Math.min(40, byWidth, byHeight)));
  return (
    <Shell dur={dur} accent={accent ?? colors.purple} title={title} caption={caption} accentDefault={colors.purple} reveal0={startP}>
      <div style={{ position: "absolute", left: 0, width: WIDTH, top: STAGE_TOP, height: bottom - STAGE_TOP, display: "flex", alignItems: "center", justifyContent: "center" }}>
        <CodeBlock code={code} lang={lang} title={codeTitle} startAt={Math.round(startP * dur)} lineReveal={Math.max(4, Math.round(0.05 * dur))} fontSize={size} accent={accent ?? colors.purple} />
      </div>
    </Shell>
  );
};

/** Axes + one or several curves, with optional sweep, area and named markers.
 * Single-curve mode: `points` (+ sweep/area). Multi-curve mode: `curves`
 * (supply/demand, compared functions) each revealed on its own cue, then
 * `markers` (equilibrium/intersection) with dashed guides to the axes. */
export const PlotScene: React.FC<
  Base & {
    points?: [number, number][];
    curves?: { points: [number, number][]; label?: string; color?: string; dash?: boolean }[];
    markers?: { x: number; y: number; label?: string; color?: string; guides?: boolean }[];
    xRange: [number, number];
    yRange?: [number, number];
    xLabel?: string;
    yLabel?: string;
    sweep?: boolean;
    area?: boolean;
    color?: string;
  }
> = ({ dur, accent, title, caption, cues, points, curves, markers, xRange, yRange, xLabel, yLabel, sweep = false, area = false, color }) => {
  const { p, w } = useP(dur);
  const clamp = { extrapolateLeft: "clamp" as const, extrapolateRight: "clamp" as const };
  // The plot fills the stage (was a 1000x580 box in the middle of the frame).
  const bottom = stageBottom(caption);
  const plotH = Math.min(720, bottom - STAGE_TOP - 30);
  const plotW = Math.min(1500, Math.round(plotH * 2.05));
  const plotStage: React.CSSProperties = { position: "absolute", left: 0, width: WIDTH, top: STAGE_TOP, height: bottom - STAGE_TOP, display: "flex", alignItems: "center", justifyContent: "center" };

  if (curves && curves.length > 0) {
    // cues[i] = curve i drawn while spoken; next cue = markers revealed.
    const starts = curves.map((_, i) => cueOr(cues, i, 0.12 + i * 0.18));
    const series = curves.map((c, i) => ({
      points: c.points,
      label: c.label,
      color: c.color,
      dash: c.dash,
      drawProgress: interpolate(p, [starts[i], starts[i] + w(0.28, 4)], [0, 1], clamp),
    }));
    const lastStart = starts[starts.length - 1];
    const cMark = Math.max(lastStart + 0.2, cueOr(cues, curves.length, 0.62));
    const marks = (markers ?? []).map((m, i) => ({
      ...m,
      guides: m.guides ?? true,
      progress: appear(p, cMark + i * 0.06, cMark + i * 0.06 + w(0.1)),
    }));
    return (
      <Shell dur={dur} accent={accent ?? colors.success} title={title} caption={caption} accentDefault={colors.success} reveal0={starts[0]}>
        <div style={plotStage}>
          <Plot series={series} markers={marks} xRange={xRange} yRange={yRange} width={plotW} height={plotH} xLabel={xLabel ?? "x"} yLabel={yLabel ?? "y"} />
        </div>
      </Shell>
    );
  }

  // cues[0] = curve drawn while spoken; cues[1] = sweep/area while spoken.
  const c0 = cueOr(cues, 0, 0.12);
  const c1 = Math.max(c0 + 0.1, cueOr(cues, 1, 0.5));
  const draw = interpolate(p, [c0, c0 + w(0.33, 4)], [0, 1], clamp);
  const fn = fnFromPoints(points ?? []);
  const sweepX = sweep ? interpolate(p, [c1, Math.min(0.95, c1 + 0.4)], [xRange[0], xRange[1]], clamp) : null;
  const areaTo = area ? interpolate(p, [c1, Math.min(0.92, c1 + 0.35)], [xRange[0], xRange[1]], clamp) : null;
  const marks = (markers ?? []).map((m, i) => ({
    ...m,
    guides: m.guides ?? true,
    progress: appear(p, c1 + i * 0.06, c1 + i * 0.06 + w(0.1)),
  }));
  return (
    <Shell dur={dur} accent={accent ?? colors.success} title={title} caption={caption} accentDefault={colors.success} reveal0={c0}>
      <div style={plotStage}>
        <Plot
          fn={fn}
          xRange={xRange}
          yRange={yRange}
          width={plotW}
          height={plotH}
          color={color ?? colors.success}
          drawProgress={draw}
          tangentAt={sweepX}
          pointAt={sweepX}
          areaTo={areaTo}
          markers={marks}
          xLabel={xLabel ?? "x"}
          yLabel={yLabel ?? "y"}
        />
      </div>
    </Shell>
  );
};

type NodeBox = { x: number; y: number; w: number; h: number; fontSize: number; start: number };

/** Where the segment from `box`'s centre along (dx, dy) leaves the box (plus a
 * small margin), so an arrow starts/ends on the card border, not under it. */
const exitPoint = (box: NodeBox, dx: number, dy: number): [number, number] => {
  const hw = box.w / 2 + 0.08;
  const hh = box.h / 2 + 0.08;
  const t = Math.min(dx ? hw / Math.abs(dx) : Infinity, dy ? hh / Math.abs(dy) : Infinity);
  return [box.x + dx * t, box.y + dy * t];
};

/** General node-edge diagram (systems, processes, relationships). x,y in Manim units. */
export const DiagramScene: React.FC<
  Base & {
    nodes: { id: string; label: string; x: number; y: number; color?: string; icon?: string }[];
    edges: { from: string; to: string; color?: string; label?: string }[];
  }
> = ({ dur, accent, title, caption, cues, nodes, edges }) => {
  const { p, w } = useP(dur);
  const frame = useCurrentFrame();
  const { fps } = useVideoConfig();
  const yTop = stageTopU();
  const yBottom = stageBottomU(caption);
  // Spread the layout to fill the stage. Models tend to cluster nodes in the
  // middle of their -6..6 x -3..3 box, leaving most of the frame empty; the
  // bounding box of the nodes is re-centred on the stage and stretched (each
  // axis at most x1.7, never shrunk — clamping below keeps cards in frame).
  const xs = nodes.map((n) => n.x);
  const ys = nodes.map((n) => n.y);
  const [x0, x1] = [Math.min(...xs), Math.max(...xs)];
  const [y0, y1] = [Math.min(...ys), Math.max(...ys)];
  const kx = x1 - x0 > 0.5 ? Math.max(1, Math.min(1.7, 11.2 / (x1 - x0))) : 1;
  const ky = y1 - y0 > 0.5 ? Math.max(1, Math.min(1.7, (yTop - yBottom - 1.9) / (y1 - y0))) : 1;
  const midY = (yTop + yBottom) / 2;
  const placed = nodes.map((n) => ({
    ...n,
    // A hyphen is a line-break opportunity for the browser but not for
    // fitText: "C-V2X" must not end a line as "C-".
    label: n.label.replace(/(?<=[\p{L}\p{N}])-(?=[\p{L}\p{N}])/gu, "\u2011"),
    x: (n.x - (x0 + x1) / 2) * kx,
    y: midY + (n.y - (y0 + y1) / 2) * ky,
  }));
  // Neighbours on the same row need room for two readable cards (and for the
  // label of an edge joining them): push crowded rows apart, keep each row
  // centred where it was, and squeeze it back only if it would leave the frame.
  const labelled = new Set(edges.filter((e) => (e.label ?? "").trim()).flatMap((e) => [`${e.from}|${e.to}`, `${e.to}|${e.from}`]));
  const rows: (typeof placed)[] = [];
  [...placed].sort((a, b) => a.y - b.y).forEach((n) => {
    const row = rows.find((r) => Math.abs(r[0].y - n.y) < 1.2);
    if (row) row.push(n);
    else rows.push([n]);
  });
  for (const row of rows) {
    if (row.length < 2) continue;
    row.sort((a, b) => a.x - b.x);
    const before = (row[0].x + row[row.length - 1].x) / 2;
    for (let i = 1; i < row.length; i++) {
      const need = labelled.has(`${row[i - 1].id}|${row[i].id}`) ? 3.9 : 3.0;
      row[i].x = Math.max(row[i].x, row[i - 1].x + need);
    }
    const after = (row[0].x + row[row.length - 1].x) / 2;
    row.forEach((n) => (n.x += before - after));
    const span = row[row.length - 1].x - row[0].x;
    const maxSpan = 12.2;
    const mid = (row[0].x + row[row.length - 1].x) / 2;
    const k = span > maxSpan ? maxSpan / span : 1;
    const shift = Math.max(-6.1 - (mid - (span * k) / 2), Math.min(6.1 - (mid + (span * k) / 2), 0));
    row.forEach((n) => (n.x = mid + (n.x - mid) * k + shift));
  }
  // Each card is sized to its label, never wider than the gap to its nearest
  // neighbour on the same row, and kept between the title bar and the caption.
  const boxes: Record<string, NodeBox> = {};
  placed.forEach((n, i) => {
    let room = 4.4;
    for (const o of placed) {
      if (o === n || Math.abs(o.y - n.y) >= 1.5) continue;
      // A labelled edge between the two keeps ~1.3 units free for its label.
      const keep = labelled.has(`${n.id}|${o.id}`) ? 1.6 : 0.3;
      room = Math.min(room, Math.abs(o.x - n.x) - keep);
    }
    const maxW = Math.max(1.7, room);
    const fit = fitText(n.label, { width: mu(maxW) - 40, maxLines: 3, max: 38, min: 22, lineHeight: 1.15 });
    const w = Math.min(maxW, Math.max(2.1, (fit.width + 52) / PX_PER_UNIT));
    const h = Math.max(1.15, ((n.icon ? 46 : 0) + fit.lines * fit.fontSize * 1.15 + 40) / PX_PER_UNIT);
    boxes[n.id] = {
      x: Math.max(-6.9 + w / 2, Math.min(6.9 - w / 2, n.x)),
      y: Math.max(yBottom + h / 2, Math.min(yTop - h / 2, n.y)),
      w,
      h,
      fontSize: fit.fontSize,
      start: cueOr(cues, i, 0.12 + i * 0.08),
    };
  });
  const firstNode = Math.min(...Object.values(boxes).map((b) => b.start));
  return (
    <Shell dur={dur} accent={accent ?? colors.user} title={title} caption={caption} reveal0={Number.isFinite(firstNode) ? firstNode : 0.12}>
      {edges.map((e, i) => {
        const a = boxes[e.from];
        const b = boxes[e.to];
        if (!a || !b) return null;
        const dx = b.x - a.x;
        const dy = b.y - a.y;
        const from = exitPoint(a, dx, dy);
        const to = exitPoint(b, -dx, -dy);
        // Overlapping cards: no room for an arrow between them.
        if ((to[0] - from[0]) * dx + (to[1] - from[1]) * dy <= 0) return null;
        // An edge never draws toward a node that hasn't appeared yet (cues can
        // reorder node reveals relative to the default grid).
        const start = Math.max(a.start, b.start) + w(0.04, 0.3 + (i % 3) * 0.15);
        const prog = interpolate(p, [start, start + w(0.1)], [0, 1], { extrapolateLeft: "clamp", extrapolateRight: "clamp" });
        const color = e.color ?? colors.muted;
        const label = (e.label ?? "").trim();
        const lengthPx = mu(Math.hypot(to[0] - from[0], to[1] - from[1]));
        const labelFit = label ? fitText(label, { width: Math.max(180, Math.min(400, lengthPx * 0.9)), maxLines: 2, max: 28, min: 20 }) : null;
        return (
          <React.Fragment key={i}>
            <Arrow from={from} to={to} color={color} width={4} progress={prog} />
            {label && labelFit ? (
              <div
                style={{
                  position: "absolute",
                  left: mx((from[0] + to[0]) / 2),
                  top: my((from[1] + to[1]) / 2),
                  transform: "translate(-50%, -50%)",
                  width: labelFit.width + 4,
                  padding: "6px 14px",
                  boxSizing: "content-box",
                  borderRadius: 10,
                  background: colors.bg,
                  border: `1px solid ${colors.edge}`,
                  color: colors.text,
                  fontFamily: fonts.sans,
                  fontSize: labelFit.fontSize,
                  fontWeight: 600,
                  lineHeight: 1.15,
                  textAlign: "center",
                  textWrap: "balance",
                  opacity: appear(p, start + w(0.06), start + w(0.12, 1.4)),
                }}
              >
                {label}
              </div>
            ) : null}
          </React.Fragment>
        );
      })}
      {placed.map((n) => {
        const box = boxes[n.id];
        const s = spring({ frame: frame - Math.round(box.start * dur), fps, config: { damping: 14, stiffness: 120 } });
        const color = n.color ?? colors.user;
        return (
          <div key={n.id} style={{ transform: `scale(${s})`, transformOrigin: `${mx(box.x)}px ${my(box.y)}px` }}>
            <Card x={box.x} y={box.y} w={box.w} h={box.h} accent={color} opacity={interpolate(p, [box.start, box.start + w(0.08)], [0, 1], { extrapolateLeft: "clamp", extrapolateRight: "clamp" })} fontPx={box.fontSize}>
              <div style={{ display: "flex", flexDirection: "column", alignItems: "center", gap: 6 }}>
                {n.icon ? <Icon name={n.icon} size={40} color={color} /> : null}
                <div style={{ width: mu(box.w) - 40, fontSize: box.fontSize, lineHeight: 1.15, textWrap: "balance", overflowWrap: "anywhere" }}>{n.label}</div>
              </div>
            </Card>
          </div>
        );
      })}
    </Shell>
  );
};

const LAYER_COLORS = [colors.user, colors.success, colors.kernel, colors.hardware, colors.purple];

/** Two-column comparison: user vs kernel, before vs after, pros vs cons. */
export const ComparisonScene: React.FC<
  Base & {
    left: { label: string; items: string[] };
    right: { label: string; items: string[] };
  }
> = ({ dur, accent, title, caption, cues, left, right }) => {
  const { p, w } = useP(dur);
  const colW = 820;
  const leftItems = (left.items ?? []).slice(0, 5);
  const rightItems = (right.items ?? []).slice(0, 5);
  // Both columns share one item size and one header size, so they read as a pair.
  const itemSize = fitTogether([...leftItems, ...rightItems], { width: colW - 124, maxLines: 3, max: 44, min: 30, weight: 500 }).fontSize;
  const headSize = fitTogether([left.label, right.label], { width: colW, maxLines: 1, max: 46, min: 30, weight: 700 }).fontSize;
  const bottom = stageBottom(caption);
  // Cue order matches the blueprint contract: all left items, then all right
  // items. Each column's zone/header leads its first cued item slightly.
  const column = (side: { label: string }, items: string[], color: string, base: number, offset: number, col: 1 | 2) => {
    const firstCue = cues?.[offset];
    const zoneStart = firstCue != null ? Math.max(0.03, firstCue - 0.08) : base;
    const zone = appear(p, zoneStart, zoneStart + w(0.1));
    return (
      <>
        <div style={{ gridColumn: col, gridRow: 1, textAlign: "center", opacity: zone, color, fontFamily: fonts.sans, fontSize: headSize, fontWeight: 700, whiteSpace: "nowrap" }}>
          {side.label}
        </div>
        {/* Sized to its content (rows stretch both zones to the same height). */}
        <div
          style={{
            gridColumn: col,
            gridRow: 2,
            display: "flex",
            flexDirection: "column",
            justifyContent: "center",
            gap: 30,
            padding: "46px 50px",
            borderRadius: mu(0.16),
            border: `2px solid ${color}`,
            background: alpha(color, 0.07),
            opacity: zone,
          }}
        >
          {items.map((it, i) => {
            const start = cueOr(cues, offset + i, base + 0.14 + i * 0.1);
            const op = appear(p, start, start + w(0.1));
            return (
              <div key={i} style={{ display: "flex", alignItems: "flex-start", gap: 16, opacity: op, transform: `translateY(${(1 - op) * 10}px)` }}>
                <div style={{ width: 15, height: 15, marginTop: (itemSize * 1.25 - 15) / 2, borderRadius: 3, background: color, flexShrink: 0, transform: "rotate(45deg)" }} />
                <span style={{ color: colors.text, fontFamily: fonts.sans, fontSize: itemSize, fontWeight: 500, lineHeight: 1.25, textWrap: "pretty" }}>{it}</span>
              </div>
            );
          })}
        </div>
      </>
    );
  };
  const firstZone = cues?.[0] != null ? Math.max(0.03, (cues[0] as number) - 0.08) : 0.1;
  return (
    <Shell dur={dur} accent={accent ?? colors.user} title={title} caption={caption} reveal0={firstZone}>
      <div
        style={{
          position: "absolute",
          left: (WIDTH - 2 * colW - 70) / 2,
          width: 2 * colW + 70,
          top: STAGE_TOP,
          height: bottom - STAGE_TOP,
          display: "grid",
          gridTemplateColumns: `${colW}px ${colW}px`,
          gridTemplateRows: "auto auto",
          columnGap: 70,
          rowGap: 26,
          alignContent: "center",
        }}
      >
        {column(left, leftItems, accent ?? colors.user, 0.1, 0, 1)}
        {column(right, rightItems, colors.kernel, 0.22, leftItems.length, 2)}
      </div>
    </Shell>
  );
};

/** Stacked system layers (app -> syscall -> kernel -> hardware), top to bottom. */
export const LayeredSystemScene: React.FC<
  Base & { layers: { label: string; sub?: string; color?: string }[] }
> = ({ dur, accent, title, caption, cues, layers }) => {
  const { p, w } = useP(dur);
  const items = (layers ?? []).slice(0, 5);
  const n = Math.max(1, items.length);
  const top = stageTopU() - 0.2;
  const bottom = stageBottomU(caption) + 0.1;
  const gap = 0.34;
  const bandH = Math.min(1.9, (top - bottom - gap * (n - 1)) / n);
  // Few layers: the stack is centred vertically instead of stretched thin.
  const stackTop = (top + bottom) / 2 + (n * bandH + (n - 1) * gap) / 2;
  const BAND_W = 12;
  const textW = mu(BAND_W) - 90;
  return (
    <Shell dur={dur} accent={accent ?? colors.user} title={title} caption={caption} reveal0={cueOr(cues, 0, 0.12)}>
      {items.map((layer, i) => {
        const cy = stackTop - bandH / 2 - i * (bandH + gap);
        const start = cueOr(cues, i, 0.12 + i * 0.12);
        const op = appear(p, start, start + w(0.12));
        const color = layer.color ?? LAYER_COLORS[i % LAYER_COLORS.length];
        // Label and sub share one line when they fit; otherwise the sub goes
        // under the label (bands are tall enough), both fitted to the band.
        const oneLine = layer.sub ? `${layer.label}   ${layer.sub}` : layer.label;
        const inline = fitText(oneLine, { width: textW, maxLines: 1, max: 46, min: 34, weight: 700 }).fits;
        return (
          <React.Fragment key={i}>
            <Zone x={0} y={cy} w={BAND_W} h={bandH} color={color} fill={alpha(color, 0.09)} opacity={op} />
            <div
              style={{
                position: "absolute",
                left: mx(-BAND_W / 2),
                width: mu(BAND_W),
                top: my(cy + bandH / 2),
                height: mu(bandH),
                display: "flex",
                flexDirection: "column",
                alignItems: "center",
                justifyContent: "center",
                gap: 2,
                opacity: op,
              }}
            >
              {inline ? (
                <div style={{ display: "flex", alignItems: "baseline", gap: 16, whiteSpace: "nowrap" }}>
                  <span style={{ color: colors.text, fontFamily: fonts.sans, fontSize: 46, fontWeight: 700 }}>{layer.label}</span>
                  {layer.sub ? <span style={{ color: colors.muted, fontFamily: fonts.sans, fontSize: 32 }}>{layer.sub}</span> : null}
                </div>
              ) : (
                <>
                  <FitText text={layer.label} width={textW} maxLines={1} max={44} min={28} weight={700} />
                  {layer.sub ? (
                    <FitText text={layer.sub} width={textW} maxLines={1} max={30} min={22} weight={400} color={colors.muted} />
                  ) : null}
                </>
              )}
            </div>
            {i < items.length - 1 ? (
              <Arrow from={[0, cy - bandH / 2]} to={[0, cy - bandH / 2 - gap]} color={colors.muted} width={3} progress={appear(p, start + w(0.08), start + w(0.16, 1.4))} />
            ) : null}
          </React.Fragment>
        );
      })}
    </Shell>
  );
};

/** Left-to-right sequence of steps along a baseline (process / lifecycle). */
export const TimelineScene: React.FC<
  Base & { steps: { label: string; sub?: string }[] }
> = ({ dur, accent, title, caption, cues, steps }) => {
  const { p, w } = useP(dur);
  const items = (steps ?? []).slice(0, 5);
  const n = Math.max(1, items.length);
  const ac = accent ?? colors.user;
  const x0 = -5.5;
  const x1 = 5.5;
  const span = n > 1 ? (x1 - x0) / (n - 1) : 0;
  // A label never spills into its neighbour's slot.
  const labelW = mu(Math.min(3.4, n > 1 ? span - 0.2 : 6));
  const labelSize = fitTogether(items.map((st) => st.label), { width: labelW, maxLines: 3, max: 38, min: 24 }).fontSize;
  // Baseline + numbered cards sit a little above the stage centre, labels hang below.
  const yLine = (stageTopU() + stageBottomU(caption)) / 2 + 0.55;
  return (
    <Shell dur={dur} accent={ac} title={title} caption={caption} reveal0={0.1}>
      {/* The baseline runs BETWEEN the cards (never behind one), so a past step
          can be dimmed with opacity in the dark and the light themes alike. */}
      {Array.from({ length: n + 1 }, (_, k) => {
        const from = k === 0 ? x0 - 0.9 - 0.45 : x0 + (k - 1) * span + 0.9 + 0.05;
        const to = k === n ? x1 + 0.9 + 0.45 : x0 + k * span - 0.9 - 0.05;
        if (n === 1 || to - from < 0.1) return null;
        const t = 0.1 + w(k * 0.03, k * 0.12);
        return <Arrow key={`b${k}`} from={[from, yLine]} to={[to, yLine]} color={colors.edge} width={4} progress={appear(p, t, t + w(0.1))} />;
      })}
      {items.map((step, i) => {
        const cx = n > 1 ? x0 + i * span : 0;
        const start = cueOr(cues, i, 0.2 + i * 0.14);
        const op = appear(p, start, start + w(0.12));
        const focus = i === items.length - 1 ? 1 : dimAt(p, cueOr(cues, i + 1, start + 0.14), 0.5);
        return (
          <React.Fragment key={i}>
            <div style={{ opacity: op * focus }}>
              <Card x={cx} y={yLine} w={1.8} h={1.2} accent={ac} fontPx={46}>{`${i + 1}`}</Card>
            </div>
            <div style={{ position: "absolute", left: mx(cx) - labelW / 2, top: my(yLine - 0.95), width: labelW, textAlign: "center", opacity: op }}>
              <div style={{ color: colors.text, fontFamily: fonts.sans, fontSize: labelSize, fontWeight: 600, lineHeight: 1.2, textWrap: "balance", overflowWrap: "anywhere" }}>{step.label}</div>
              {step.sub ? <FitText text={step.sub} width={labelW} maxLines={2} max={28} min={20} weight={400} color={colors.muted} style={{ marginTop: 8 }} /> : null}
            </div>
          </React.Fragment>
        );
      })}
    </Shell>
  );
};

/** A shell command typed out, with its output below (CLI / syscall demos). */
export const TerminalScene: React.FC<Base & { command: string; output?: string }> = ({
  dur,
  accent,
  title,
  caption,
  cues,
  command,
  output,
}) => {
  const { p, w } = useP(dur);
  // cues[0] = command typed while spoken; cues[1] = output revealed while spoken.
  const c0 = cueOr(cues, 0, 0.12);
  const c1 = Math.max(c0 + 0.12, cueOr(cues, 1, 0.55));
  const typed = interpolate(p, [c0, c0 + w(0.38, Math.max(1.2, command.length / 20))], [0, 1], { extrapolateLeft: "clamp", extrapolateRight: "clamp" });
  const termW = 12.6;
  // Output is mono and never re-flowed by the model: size it to its longest line.
  const outLines = (output ?? "").split("\n");
  const outLongest = outLines.reduce((a, b) => (b.length > a.length ? b : a), "");
  const perChar = measureText("M", 100, 400, fonts.mono) / 100 || 0.6;
  const outSize = Math.floor(Math.max(20, Math.min(34, (mu(termW) - 20) / Math.max(1, outLongest.length * perChar), 430 / Math.max(1, outLines.length * 1.5))));
  const termY = output ? 1.5 : 0.1;
  return (
    <Shell dur={dur} accent={accent ?? colors.user} title={title} caption={caption} reveal0={Math.max(0.03, c0 - 0.06)}>
      <Terminal x={0} y={termY} w={termW} h={1.3} text={`$ ${command}`} typed={typed} opacity={appear(p, Math.max(0.03, c0 - w(0.06)), c0 + w(0.04))} />
      {output ? (
        <div
          style={{
            position: "absolute",
            left: mx(-termW / 2),
            top: my(termY - 0.95),
            width: mu(termW),
            opacity: appear(p, c1, c1 + w(0.15)),
            fontFamily: fonts.mono,
            fontSize: outSize,
            lineHeight: 1.5,
            color: colors.muted,
            whiteSpace: "pre-line",
            direction: "ltr",
          }}
        >
          {output}
        </div>
      ) : null}
    </Shell>
  );
};

/** A grid of labelled cells: memory, page tables, registers, stack frames. */
export const MemoryScene: React.FC<Base & { cells: MemoryCell[]; cols?: number }> = ({ dur, accent, title, caption, cues, cells, cols }) => {
  const { p } = useP(dur);
  const ac = accent ?? colors.user;
  // The grid reveals progressively from the first spoken cue to the last.
  const c0 = cueOr(cues, 0, 0.12);
  const cEnd = Math.max(c0 + 0.15, lastCue(cues, 0.7));
  // Cells as large as the stage allows (the grid used to be ~2/3 of the width).
  const colsUsed = Math.max(1, Math.min(cols ?? 4, cells.length || 1));
  const rows = Math.max(1, Math.ceil(cells.length / colsUsed));
  const gap = 0.3;
  const cellW = Math.min(3.2, (13.2 - (colsUsed - 1) * gap) / colsUsed);
  const cellH = Math.min(1.5, (stageTopU() - stageBottomU(caption) - 0.5 - (rows - 1) * gap) / rows);
  return (
    <Shell dur={dur} accent={ac} title={title} caption={caption} reveal0={c0}>
      <MemoryGrid cells={cells} cols={colsUsed} cellW={cellW} cellH={cellH} gap={gap} x={0} y={(stageTopU() + stageBottomU(caption)) / 2} reveal={appear(p, c0, cEnd)} accent={ac} />
    </Shell>
  );
};

/** A packet travelling left-to-right through a row of stages (data flow / syscall path). */
export const FlowScene: React.FC<Base & { stages: { label: string; sub?: string; icon?: string }[] }> = ({ dur, accent, title, caption, cues, stages }) => {
  const { p, w } = useP(dur);
  const items = (stages ?? []).slice(0, 5);
  const n = Math.max(1, items.length);
  const ac = accent ?? colors.success;
  const x0 = -5.4;
  const x1 = 5.4;
  const span = n > 1 ? (x1 - x0) / (n - 1) : 0;
  const xs = items.map((_, i) => (n > 1 ? x0 + i * span : 0));
  const y = (stageTopU() + stageBottomU(caption)) / 2 + 0.25;
  // The token's journey spans first-cue -> last-cue, so it sits on the stage
  // currently being narrated instead of sweeping at a fixed pace.
  const t0 = cueOr(cues, 0, 0.22);
  const t1 = Math.max(t0 + 0.2, lastCue(cues, 0.9));
  const travel = appear(p, t0, t1); // 0..1 across the whole row
  const segF = travel * (n - 1);
  const seg = Math.max(0, Math.min(n - 2, Math.floor(segF)));
  const segP = n > 1 ? segF - seg : 0;
  const active = Math.min(n - 1, Math.round(travel * (n - 1)));
  // Cards and their sub-captions stay inside their own slot; one label size
  // for every stage, fitted to the card (icon above the label).
  const cardW = n > 1 ? Math.min(2.7, span - 0.4) : 3.0;
  const labelW = mu(cardW) - 32;
  const hasIcon = items.some((st) => st.icon);
  const labelFit = fitTogether(items.map((st) => st.label), { width: labelW, maxLines: hasIcon ? 2 : 3, max: 34, min: 22, lineHeight: 1.15 });
  const labelSize = labelFit.fontSize;
  const cardH = Math.max(1.2, ((hasIcon ? 46 : 0) + labelFit.lines * labelSize * 1.15 + 40) / PX_PER_UNIT);
  const subW = n > 1 ? Math.min(2.9, span - 0.15) : 3.4;
  return (
    <Shell dur={dur} accent={ac} title={title} caption={caption} reveal0={0.1}>
      {items.slice(0, -1).map((_, i) => (
        <Arrow key={i} from={[xs[i] + cardW / 2 + 0.05, y]} to={[xs[i + 1] - cardW / 2 - 0.05, y]} color={colors.edge} width={4} progress={appear(p, 0.1, 0.1 + w(0.15, 1))} />
      ))}
      {items.map((st, i) => {
        const c = 0.12 + w(i * 0.06, i * 0.5);
        const op = appear(p, c, c + w(0.1));
        return (
          <React.Fragment key={i}>
            <div style={{ opacity: op }}>
              <Card x={xs[i]} y={y} w={cardW} h={cardH} accent={ac} glow={i === active ? 0.85 : 0} fontPx={labelSize}>
                <div style={{ display: "flex", flexDirection: "column", alignItems: "center", gap: 6 }}>
                  {st.icon ? <Icon name={st.icon} size={38} color={ac} /> : null}
                  <div style={{ width: labelW, fontSize: labelSize, lineHeight: 1.15, textWrap: "balance", overflowWrap: "anywhere" }}>{st.label}</div>
                </div>
              </Card>
            </div>
            {st.sub ? <Caption x={xs[i]} y={y - cardH / 2 - 0.55} label={st.sub} color={colors.muted} size={27} width={subW} opacity={op} /> : null}
          </React.Fragment>
        );
      })}
      {n > 1 ? <FlowToken from={[xs[seg], y + cardH / 2 + 0.35]} to={[xs[seg + 1], y + cardH / 2 + 0.35]} progress={segP} color={ac} opacity={appear(p, 0.2, 0.2 + w(0.1))} /> : null}
    </Shell>
  );
};

/** Animated bar chart for quantities / benchmarks / comparisons. Simple
 * (`bars`) or grouped (`groups` x `series`, with a legend). Each category
 * grows on its own narration cue. */
export const BarChartScene: React.FC<Base & { bars?: Bar[]; groups?: string[]; series?: BarSeries[]; unit?: string }> = ({
  dur,
  accent,
  title,
  caption,
  cues,
  bars,
  groups,
  series,
  unit,
}) => {
  const { p, w } = useP(dur);
  const grouped = Boolean(groups && groups.length && series && series.length);
  const n = Math.max(1, grouped ? groups!.length : (bars ?? []).length);
  let prev = -1;
  const reveal = Array.from({ length: n }, (_, i) => {
    // Cues keep their spoken order; a missing cue falls back to an even stagger.
    const start = Math.max(prev + 0.03, cueOr(cues, i, 0.15 + (i * 0.45) / Math.max(1, n - 1)));
    prev = start;
    return appear(p, start, start + w(0.1));
  });
  const width = 1660;
  const bottom = stageBottom(caption);
  const firstBar = cueOr(cues, 0, 0.15);
  return (
    <Shell dur={dur} accent={accent ?? colors.user} title={title} caption={caption} reveal0={firstBar}>
      <div style={{ position: "absolute", left: (WIDTH - width) / 2, top: STAGE_TOP + 16, width, height: bottom - STAGE_TOP - 16 }}>
        <BarChart bars={bars} groups={groups} series={series} unit={unit} reveal={reveal} width={width} height={bottom - STAGE_TOP - 16} />
      </div>
    </Shell>
  );
};

/** A single big animated number for a metric (throughput, size, count, latency). */
export const CounterScene: React.FC<
  Base & { value: number; prefix?: string; suffix?: string; label?: string; decimals?: number }
> = ({ dur, accent, title, caption, value, prefix, suffix, label, decimals }) => {
  const { p, w } = useP(dur);
  const ac = accent ?? colors.kernel;
  // Mono digits ~0.6 em; prefix/suffix render at half size (see Counter).
  const chars = value.toFixed(decimals ?? 0).length * 1.08 + 0.5 * ((prefix ?? "").length + (suffix ?? "").length);
  const counterSize = Math.floor(Math.max(90, Math.min(220, 1640 / Math.max(1, chars * 0.62))));
  return (
    <Shell dur={dur} accent={ac} title={title} caption={caption} accentDefault={colors.kernel}>
      <div style={{ position: "absolute", left: 0, width: WIDTH, top: STAGE_TOP, height: stageBottom(caption) - STAGE_TOP, display: "flex", flexDirection: "column", alignItems: "center", justifyContent: "center", gap: 30 }}>
        <Counter value={value} progress={appear(p, w(0.15, 1.2), w(0.15, 1.2) + w(0.55, 3))} prefix={prefix} suffix={suffix} decimals={decimals ?? 0} color={ac} fontSize={counterSize} />
        {label ? (
          <FitText text={label} width={1500} maxLines={2} max={56} min={36} weight={600} style={{ opacity: appear(p, w(0.3, 2), w(0.3, 2) + w(0.2)) }} />
        ) : null}
      </div>
    </Shell>
  );
};

type MediaBase = Base & {
  src: string;
  credit?: string;
  motion?: "ken-burns" | "pan-left" | "pan-right" | "push-in" | "static";
};

const mediaTransform = (p: number, motion: MediaBase["motion"]): string => {
  if (motion === "static") return "scale(1.02)";
  const zoom = interpolate(p, [0, 1], motion === "ken-burns" ? [1.04, 1.16] : [1.03, 1.10]);
  const dx = motion === "pan-left" ? interpolate(p, [0, 1], [30, -30]) : motion === "pan-right" ? interpolate(p, [0, 1], [-30, 30]) : 0;
  return `translateX(${dx}px) scale(${zoom})`;
};

const MediaChrome: React.FC<MediaBase & {children: React.ReactNode}> = ({dur, title, caption, credit, accent, children}) => {
  const { p, w } = useP(dur);
  return (
    // Text over a photo sits on a dark gradient in every theme: ON_DARK keeps
    // it light even in the paper theme.
    <AbsoluteFill style={{...ON_DARK, backgroundColor: colors.bg, overflow: "hidden"}}>
      {children}
      <AbsoluteFill style={{background: "linear-gradient(180deg, rgba(5,8,13,.74) 0%, rgba(5,8,13,.06) 36%, rgba(5,8,13,.18) 62%, rgba(5,8,13,.86) 100%)"}} />
      {title ? <TitleBar label={title} accent={accent ?? colors.user} opacity={appear(p, 0, w(0.1))} /> : null}
      {caption ? <Caption x={0} y={-2.85} label={caption} color={colors.text} size={38} opacity={appear(p, 0.56, 0.56 + w(0.12))} width={12.5} /> : null}
      {credit ? (
        <div style={{position: "absolute", right: 42, bottom: 28, color: "rgba(236,241,248,.62)", fontFamily: fonts.sans, fontSize: 18}}>
          {credit}
        </div>
      ) : null}
      <div style={{position: "absolute", left: 0, bottom: 0, width: `${interpolate(p, [0, 1], [0, 100])}%`, height: 4, background: accent ?? colors.user, opacity: .72}} />
    </AbsoluteFill>
  );
};

/** Licensed still with deterministic editorial camera movement. */
export const ImageScene: React.FC<MediaBase> = ({dur, src, motion = "ken-burns", ...rest}) => {
  const { p } = useP(dur);
  return (
    <MediaChrome dur={dur} src={src} motion={motion} {...rest}>
      <Img
        src={staticFile(src)}
        style={{width: "100%", height: "100%", objectFit: "cover", transform: mediaTransform(p, motion), filter: "saturate(.9) contrast(1.05)"}}
      />
    </MediaChrome>
  );
};

/** Real B-roll, looped deterministically when shorter than the narration. */
export const FootageScene: React.FC<MediaBase & {mediaDurationSeconds?: number}> = ({
  dur,
  src,
  motion = "push-in",
  mediaDurationSeconds = 8,
  ...rest
}) => {
  const { p } = useP(dur);
  const {fps} = useVideoConfig();
  const loopFrames = Math.max(1, Math.round(mediaDurationSeconds * fps));
  return (
    <MediaChrome dur={dur} src={src} motion={motion} {...rest}>
      <Loop durationInFrames={loopFrames}>
        <OffthreadVideo
          src={staticFile(src)}
          muted
          style={{width: "100%", height: "100%", objectFit: "cover", transform: mediaTransform(p, motion), filter: "saturate(.88) contrast(1.06)"}}
        />
      </Loop>
    </MediaChrome>
  );
};

// --- FigureScene: a real figure from the user's document ------------------- //

type FigureCallout = { label: string; region?: string; box?: [number, number, number, number] };
type Cam = { s: number; x: number; y: number };

const clampN = (v: number, lo: number, hi: number): number => Math.max(lo, Math.min(hi, v));
const lerpN = (a: number, b: number, t: number): number => a + (b - a) * t;

/** Drop a leading "Fig. 2 —" from the caption: the credit line under the
 * figure already reads "Figure 2 · <document>". */
const stripFigureLabel = (caption: string, label?: string): string => {
  const num = (label ?? "").replace(/^\D+/, "").trim();
  if (!num) return caption;
  const escaped = num.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const out = caption.replace(new RegExp(`^\\s*(fig(ure)?\\.?|figura|abbildung)\\s*${escaped}(?![0-9a-z])\\s*[.:·—–-]*\\s*`, "i"), "");
  return out.trim() ? out.charAt(0).toUpperCase() + out.slice(1) : caption;
};

/**
 * A figure cropped from the uploaded document, always shown whole (contain,
 * never cover) on a paper-white card, with numbered callouts revealed on their
 * narration cues. A callout carrying a `box` (normalised [x, y, w, h], set by
 * the worker from the vision pass) zooms the camera onto that region and
 * spotlights it; the camera returns to the whole figure after the last one.
 * Callouts without a box are only listed beside the figure.
 */
export const FigureScene: React.FC<
  Base & { src: string; aspect?: number; callouts?: FigureCallout[]; credit?: string; figureLabel?: string }
> = ({ dur, accent, title, caption: rawCaption, cues, src, aspect = 1.4, callouts = [], credit, figureLabel }) => {
  const { p, w } = useP(dur);
  const ac = accent ?? colors.user;
  const caption = rawCaption ? stripFigureLabel(rawCaption, figureLabel) : rawCaption;
  const items = callouts.filter((c) => c && c.label).slice(0, 5);
  const n = items.length;
  const starts = items.map((_, i) => cueOr(cues, i, 0.16 + (0.62 * i) / Math.max(1, n)));
  const wide = aspect >= 1.9;

  // Stage: below the title bar, above the caption line. The figure and its
  // callout list are laid out as one group centred in the stage: list on the
  // right for upright figures, a row of chips below for wide ones.
  const top = STAGE_TOP - 6;
  const bottom = stageBottom(caption);
  const left = 64;
  const right = WIDTH - 64;
  const creditH = credit ? 34 : 0;
  const pad = 18;
  const gap = 56;
  const listW = 520;
  const layout = n === 0 ? "alone" : wide ? "stacked" : "side";
  const labels = items.map((c) => c.label);
  // Stacked: ONE row of equal chips (never wraps onto the caption), every
  // label fitted to its chip on <= 2 lines; the row's height is reserved.
  const chipGap = 16;
  const chipW = Math.min(440, (right - left - (n - 1) * chipGap) / Math.max(1, n));
  const chipBadge = 38;
  const chipFit = fitTogether(labels, { width: chipW - 32 - chipBadge - 12, maxLines: 2, max: 32, min: 22 });
  const rowH = Math.max(chipBadge, chipFit.lines * chipFit.fontSize * 1.18) + 24;
  // Side: a column of callouts beside the figure, labels on <= 2 lines.
  const listFit = fitTogether(labels, { width: listW - 40 - 48 - 18, maxLines: 3, max: 36, min: 26 });
  const availW = (layout === "side" ? right - left - listW - gap : right - left) - 2 * pad;
  const availH = bottom - top - 2 * pad - creditH - (layout === "stacked" ? rowH + 24 : 0);
  let imgW = availW;
  let imgH = availW / aspect;
  if (imgH > availH) {
    imgH = availH;
    imgW = availH * aspect;
  }
  const cardW = imgW + 2 * pad;
  const cardH = imgH + 2 * pad;
  const groupW = layout === "side" ? cardW + gap + listW : cardW;
  const groupH = cardH + creditH + (layout === "stacked" ? 24 + rowH : 0);
  const cardX = (WIDTH - groupW) / 2;
  const cardY = top + (bottom - top - groupH) / 2;

  // Camera: keyframes at each callout cue, eased over ~0.8 s.
  const overview: Cam = { s: 1, x: 0, y: 0 };
  const focusOn = ([bx, by, bw, bh]: [number, number, number, number]): Cam => {
    const s = clampN(Math.min(0.78 / Math.max(bw, 0.01), 0.78 / Math.max(bh, 0.01)), 1, 2.4);
    const cx = (bx + bw / 2) * imgW;
    const cy = (by + bh / 2) * imgH;
    return {
      s,
      x: clampN(imgW / 2 - cx * s, imgW - imgW * s, 0),
      y: clampN(imgH / 2 - cy * s, imgH - imgH * s, 0),
    };
  };
  const half = clampN(12 / dur, 0.015, 0.05);
  const anyBox = items.some((c) => c.box);
  const returnAt = anyBox ? Math.min(0.94, Math.max((starts[n - 1] ?? 0) + 0.16, 0.84)) : 2;
  const keys = items.map((c, i) => ({ at: starts[i], cam: c.box ? focusOn(c.box) : overview }));
  if (anyBox) keys.push({ at: returnAt, cam: overview });
  let cam = overview;
  for (const k of keys) {
    const a = beat(p, k.at - half, k.at + half);
    cam = { s: lerpN(cam.s, k.cam.s, a), x: lerpN(cam.x, k.cam.x, a), y: lerpN(cam.y, k.cam.y, a) };
  }
  const activeWeight = (i: number): number => {
    const end = i + 1 < n ? starts[i + 1] : returnAt;
    return beat(p, starts[i] - half, starts[i] + half) * (1 - beat(p, end - half, end + half));
  };
  const summary = anyBox ? beat(p, returnAt, returnAt + 2 * half) : 0;

  const enter = appear(p, 0, w(0.06));
  // A slow push-in keeps the frame alive between callouts (no frozen stretch).
  const drift = 1 + 0.018 * p;

  const badge = (i: number, size: number, opacity: number): React.ReactNode => (
    <div
      style={{
        width: size,
        height: size,
        borderRadius: size / 2,
        background: ac,
        color: "#FFFFFF",
        fontFamily: fonts.sans,
        fontWeight: 800,
        fontSize: size * 0.55,
        display: "flex",
        alignItems: "center",
        justifyContent: "center",
        boxShadow: "0 4px 14px rgba(0,0,0,.35)",
        opacity,
        flexShrink: 0,
      }}
    >
      {i + 1}
    </div>
  );

  return (
    <Shell dur={dur} accent={ac} title={title} caption={caption}>
      <div
        style={{
          position: "absolute",
          left: cardX,
          top: cardY,
          width: cardW,
          height: cardH,
          padding: pad,
          boxSizing: "border-box",
          background: "#FFFFFF",
          borderRadius: 16,
          boxShadow: shadows.lift,
          opacity: enter,
          transform: `translateY(${(1 - enter) * 24}px) scale(${drift})`,
        }}
      >
        <div style={{ position: "relative", width: imgW, height: imgH, overflow: "hidden", borderRadius: 4 }}>
          <div
            style={{
              position: "absolute",
              left: 0,
              top: 0,
              width: imgW,
              height: imgH,
              transformOrigin: "0 0",
              transform: `translate(${cam.x}px, ${cam.y}px) scale(${cam.s})`,
            }}
          >
            <Img src={staticFile(src)} style={{ width: imgW, height: imgH, objectFit: "contain", display: "block" }} />
            {items.map((c, i) => {
              if (!c.box) return null;
              const [bx, by, bw, bh] = c.box;
              const w = activeWeight(i);
              const shown = Math.max(w, summary * 0.9);
              if (shown <= 0.001) return null;
              return (
                <div
                  key={i}
                  style={{
                    position: "absolute",
                    left: bx * imgW,
                    top: by * imgH,
                    width: bw * imgW,
                    height: bh * imgH,
                    border: `${4 / cam.s}px ${w > summary ? "solid" : "dashed"} ${ac}`,
                    borderRadius: 8 / cam.s,
                    // Spotlight: dim everything outside the active region.
                    boxShadow: w > 0.001 ? `0 0 0 4000px rgba(8,11,17,${0.42 * w})` : undefined,
                    opacity: shown,
                  }}
                >
                  {/* Badge on the region's corner, kept inside the figure. */}
                  <div
                    style={{
                      position: "absolute",
                      left: Math.max(-22 / cam.s, -bx * imgW),
                      top: Math.max(-22 / cam.s, -by * imgH),
                    }}
                  >
                    {badge(i, 44 / cam.s, 1)}
                  </div>
                </div>
              );
            })}
          </div>
        </div>
      </div>
      {credit ? (
        <div
          style={{
            position: "absolute",
            left: cardX,
            top: cardY + cardH + 12,
            width: cardW,
            textAlign: "right",
            color: colors.muted,
            fontFamily: fonts.sans,
            fontSize: 20,
            whiteSpace: "nowrap",
            overflow: "hidden",
            textOverflow: "ellipsis",
            opacity: enter,
          }}
        >
          {credit}
        </div>
      ) : null}
      {n > 0 ? (
        <div
          style={{
            position: "absolute",
            ...(layout === "stacked"
              ? { left, top: cardY + cardH + creditH + 24, width: right - left, height: rowH, flexDirection: "row" as const, justifyContent: "center", gap: chipGap }
              : { left: cardX + cardW + gap, top, width: listW, height: bottom - top, flexDirection: "column" as const, justifyContent: "center", gap: 22 }),
            display: "flex",
          }}
        >
          {items.map((c, i) => {
            const shown = appear(p, starts[i] - half, starts[i] + half);
            const active = activeWeight(i);
            const current = anyBox ? Math.max(active, summary) : i === n - 1 || p < (starts[i + 1] ?? 2) ? 1 : 0;
            return (
              <div
                key={i}
                style={{
                  display: "flex",
                  alignItems: "center",
                  gap: layout === "stacked" ? 12 : 18,
                  ...(layout === "stacked" ? { width: chipW, height: rowH, padding: "0 16px" } : { padding: "14px 20px" }),
                  boxSizing: "border-box",
                  borderRadius: 14,
                  background: alpha(colors.panel, 0.85),
                  border: `2px solid ${active > 0.5 ? ac : colors.edge}`,
                  opacity: shown * (0.5 + 0.5 * current),
                  transform: layout === "stacked" ? `translateY(${(1 - shown) * 18}px)` : `translateX(${(1 - shown) * 28}px)`,
                }}
              >
                {badge(i, layout === "stacked" ? chipBadge : 48, 1)}
                <div
                  style={{
                    minWidth: 0,
                    color: colors.text,
                    fontFamily: fonts.sans,
                    fontSize: layout === "stacked" ? chipFit.fontSize : listFit.fontSize,
                    fontWeight: 600,
                    lineHeight: 1.18,
                    textWrap: "balance",
                    overflowWrap: "anywhere",
                  }}
                >
                  {c.label}
                </div>
              </div>
            );
          })}
        </div>
      ) : null}
    </Shell>
  );
};

/** A full-screen headline quotation revealed word-by-word, optional attribution. */
export const QuoteScene: React.FC<Base & { quote: string; author?: string }> = ({
  dur,
  accent,
  cues,
  quote = "",
  author,
}) => {
  const { p, w } = useP(dur);
  const ac = accent ?? colors.user;
  const cQuote = cueOr(cues, 0, 0.12);
  const cAuthor = Math.max(cQuote + 0.1, cueOr(cues, 1, 0.6));
  const size = quote.length > 160 ? 56 : quote.length > 90 ? 72 : 92;
  return (
    <AbsoluteFill>
      <AmbientBackground accent={ac} />
      <div
        style={{
          position: "absolute",
          inset: 0,
          display: "flex",
          flexDirection: "column",
          alignItems: "center",
          justifyContent: "center",
          padding: "0 12%",
          textAlign: "center",
        }}
      >
        <div
          style={{
            fontSize: 180,
            lineHeight: "120px",
            color: ac,
            opacity: appear(p, w(0.04), w(0.04) + w(0.08)) * 0.45,
            fontFamily: fonts.sans,
          }}
        >
          {"“"}
        </div>
        <TextReveal text={quote} fontSize={size} color={colors.text} delay={cQuote * dur} staggerDelay={4} />
        {author ? (
          <div
            style={{
              marginTop: mu(0.5),
              fontSize: 34,
              color: colors.muted,
              opacity: appear(p, cAuthor, cAuthor + w(0.1)),
              fontFamily: fonts.sans,
            }}
          >
            {"— "}
            {author}
          </div>
        ) : null}
      </div>
    </AbsoluteFill>
  );
};

// --- SplitFocusScene: two live panels with bounded "kinds" ---------------- //
type SplitPanel =
  | { kind: "code"; code: string; lang?: string; codeTitle?: string }
  | { kind: "plot"; points: [number, number][]; xRange: [number, number]; yRange?: [number, number]; xLabel?: string; yLabel?: string }
  | { kind: "formula"; formulas: string[] }
  | { kind: "bullets"; bullets: string[]; heading?: string }
  | { kind: "terminal"; command: string; output?: string };

const fnFromPoints = (points: [number, number][]) => (x: number): number => {
  if (points.length === 0) return 0;
  if (x <= points[0][0]) return points[0][1];
  for (let i = 1; i < points.length; i++) {
    if (x <= points[i][0]) {
      const [x0, y0] = points[i - 1];
      const [x1, y1] = points[i];
      const t = (x - x0) / (x1 - x0 || 1);
      return y0 + t * (y1 - y0);
    }
  }
  return points[points.length - 1][1];
};

const SplitPanelView: React.FC<{ panel: SplitPanel; p: number; start: number; accent: string; w: (frac: number, maxSeconds?: number) => number }> = ({ panel, p, start, accent, w }) => {
  const reveal = appear(p, start, start + w(0.12));
  const wrap = (children: React.ReactNode) => (
    <div
      style={{
        opacity: reveal,
        width: "100%",
        height: "100%",
        display: "flex",
        flexDirection: "column",
        alignItems: "center",
        justifyContent: "center",
        padding: "0 5%",
        boxSizing: "border-box",
      }}
    >
      {children}
    </div>
  );
  if (panel.kind === "code") {
    // Half-width panel: fit the longest line and the line count (code never wraps).
    const lines = panel.code.replace(/\n+$/, "").split("\n");
    const longest = lines.reduce((a, b) => (b.length > a.length ? b : a), "");
    const perChar = measureText("M", 100, 400, fonts.mono) / 100 || 0.6;
    const size = Math.floor(Math.max(18, Math.min(32, 800 / Math.max(1, longest.length * perChar), 560 / Math.max(1, lines.length * 1.55))));
    return wrap(<CodeBlock code={panel.code} lang={panel.lang ?? "python"} fontSize={size} startAt={start} title={panel.codeTitle} accent={accent} />);
  }
  if (panel.kind === "terminal") {
    const text = `$ ${panel.command}${panel.output ? "\n" + panel.output : ""}`;
    return wrap(
      <pre
        style={{
          ...ON_DARK,
          fontFamily: fonts.mono,
          fontSize: 30,
          color: colors.text,
          background: "#101722",
          border: `2px solid ${accent}`,
          borderRadius: 16,
          padding: 28,
          margin: 0,
          maxWidth: "100%",
          whiteSpace: "pre-wrap",
          textAlign: "left",
        }}
      >
        {text}
      </pre>,
    );
  }
  if (panel.kind === "formula") {
    return wrap(
      <div style={{ display: "flex", flexDirection: "column", gap: 28, alignItems: "center" }}>
        {panel.formulas.map((tex, i) => (
          <MathFormula key={i} tex={tex} display fontSize={texFontSize(tex, 64, 820, 30)} color={colors.text} delay={start + i * 0.12} />
        ))}
      </div>,
    );
  }
  if (panel.kind === "bullets") {
    return wrap(
      <div style={{ display: "flex", flexDirection: "column", gap: 22, alignItems: "flex-start" }}>
        {panel.heading ? (
          <div style={{ fontSize: 46, fontWeight: 700, color: accent, fontFamily: fonts.sans, marginBottom: 8 }}>{panel.heading}</div>
        ) : null}
        {panel.bullets.map((b, i) => (
          <div
            key={i}
            style={{ fontSize: 40, lineHeight: 1.25, color: colors.text, fontFamily: fonts.sans, opacity: appear(p, start + 0.1 + i * 0.1, start + 0.1 + i * 0.1 + w(0.1)) }}
          >
            {"• "}
            {b}
          </div>
        ))}
      </div>,
    );
  }
  return wrap(
    <Plot
      fn={fnFromPoints(panel.points)}
      xRange={panel.xRange}
      yRange={panel.yRange}
      width={860}
      height={600}
      color={accent}
      drawProgress={beat(p, start, start + w(0.33, 4))}
      xLabel={panel.xLabel ?? "x"}
      yLabel={panel.yLabel ?? "y"}
    />,
  );
};

/** Two live panels side by side (cause/effect, code + its result). */
export const SplitFocusScene: React.FC<Base & { left: SplitPanel; right: SplitPanel }> = ({ dur, accent, title, caption, cues, left, right }) => {
  const { p, w } = useP(dur);
  const ac = accent ?? colors.user;
  const cLeft = cueOr(cues, 0, 0.14);
  const cRight = Math.max(cLeft + 0.05, cueOr(cues, 1, 0.4));
  return (
    <Shell dur={dur} accent={ac} title={title} caption={caption} reveal0={cLeft}>
      <div style={{ position: "absolute", left: 0, top: STAGE_TOP + 10, width: WIDTH, height: stageBottom(caption) - STAGE_TOP - 20, display: "flex" }}>
        <div style={{ width: WIDTH / 2, height: "100%", position: "relative" }}>
          <SplitPanelView panel={left} p={p} start={cLeft} accent={ac} w={w} />
        </div>
        <div style={{ width: WIDTH / 2, height: "100%", position: "relative" }}>
          <SplitPanelView panel={right} p={p} start={cRight} accent={colors.success} w={w} />
        </div>
      </div>
      <div style={{ position: "absolute", left: WIDTH / 2 - 1, top: STAGE_TOP + 30, width: 2, height: stageBottom(caption) - STAGE_TOP - 60, background: colors.edge, opacity: 0.5 }} />
    </Shell>
  );
};

// --- ZoomNarrativeScene: a camera that pans/zooms across a canvas ---------- //
type CanvasItem = { id: string; label: string; x: number; y: number; sub?: string; detail?: string };

/** Camera zooms/pans across a virtual canvas, focusing each path stop in turn. */
export const ZoomNarrativeScene: React.FC<Base & { canvas: CanvasItem[]; path: string[] }> = ({ dur, accent, title, cues, canvas, path }) => {
  const { p, w } = useP(dur);
  const ac = accent ?? colors.user;
  const byId: Record<string, CanvasItem> = Object.fromEntries(canvas.map((c) => [c.id, c]));
  const stops = path.map((id) => byId[id]).filter(Boolean) as CanvasItem[];
  if (stops.length === 0) {
    return (
      <AbsoluteFill>
        <AmbientBackground accent={ac} />
      </AbsoluteFill>
    );
  }
  // Strictly-increasing camera keyframes: one per stop (at its cue), then an
  // overview keyframe (scale 1, centred) at the end.
  const times: number[] = [];
  let prev = 0;
  stops.forEach((_, i) => {
    const raw = cueOr(cues, i, 0.12 + (i * (0.82 - 0.12)) / Math.max(1, stops.length));
    const v = Math.max(prev + 0.001, raw);
    times.push(v);
    prev = v;
  });
  const overview = Math.max(prev + 0.02, 0.92);
  times.push(overview);
  const ZOOM = 1.9;
  const targetsX = stops.map((s) => s.x).concat([0]);
  const targetsY = stops.map((s) => s.y).concat([0]);
  const scales = stops.map(() => ZOOM).concat([1]);
  const clampOpts = { extrapolateLeft: "clamp" as const, extrapolateRight: "clamp" as const };
  const camX = interpolate(p, times, targetsX, clampOpts);
  const camY = interpolate(p, times, targetsY, clampOpts);
  const scale = interpolate(p, times, scales, clampOpts);
  // Move so the focused world point lands at screen centre, scaled about centre.
  const tx = -camX * mu(1) * scale;
  const ty = camY * mu(1) * scale;
  return (
    <AbsoluteFill>
      <AmbientBackground accent={ac} />
      {title ? <TitleBar label={title} accent={ac} opacity={appear(p, 0, w(0.08))} /> : null}
      <AbsoluteFill style={{ transform: `translate(${tx}px, ${ty}px) scale(${scale})`, transformOrigin: "center center" }}>
        {canvas.map((item) => {
          const stopIdx = path.indexOf(item.id);
          const focusT = times[stopIdx >= 0 ? stopIdx : 0];
          const reveal = appear(p, focusT, focusT + w(0.1));
          return (
            <div key={item.id} style={{ opacity: 0.32 + 0.68 * reveal }}>
              <Card x={item.x} y={item.y} w={2.4} h={1.2} accent={ac} glow={reveal} fontPx={28}>
                {item.sub ? (
                  <div style={{ display: "flex", flexDirection: "column", alignItems: "center", gap: 2 }}>
                    <FitText text={item.label} width={mu(2.4) - 28} maxLines={2} max={26} min={16} lineHeight={1.12} />
                    <FitText text={item.sub} width={mu(2.4) - 28} maxLines={1} max={18} min={13} weight={400} color={colors.muted} />
                  </div>
                ) : (
                  item.label
                )}
              </Card>
              {item.detail ? (
                <Caption x={item.x} y={item.y - 0.95} label={item.detail} color={colors.muted} size={18} opacity={reveal} width={3} />
              ) : null}
            </div>
          );
        })}
      </AbsoluteFill>
    </AbsoluteFill>
  );
};

// --- NetworkMapScene: an animated node-link graph -------------------------- //
type NetNode = { id: string; label: string; x: number; y: number; group?: string };
type NetLink = { a: string; b: string; label?: string };

const NET_GROUP_COLORS = [colors.user, colors.success, colors.purple, colors.kernel];

/** Animated node-link graph; nodes light up on cue, edges draw after both ends. */
export const NetworkMapScene: React.FC<Base & { nodes: NetNode[]; links: NetLink[] }> = ({ dur, accent, title, caption, cues, nodes, links }) => {
  const { p, w } = useP(dur);
  const ac = accent ?? colors.user;
  const indexOf: Record<string, number> = Object.fromEntries(nodes.map((n, i) => [n.id, i]));
  const byId: Record<string, NetNode> = Object.fromEntries(nodes.map((n) => [n.id, n]));
  const groups = Array.from(new Set(nodes.map((n) => n.group ?? "_")));
  const colorFor = (n: NetNode) => NET_GROUP_COLORS[groups.indexOf(n.group ?? "_") % NET_GROUP_COLORS.length] ?? ac;
  const nodeCue = (i: number) => cueOr(cues, i, 0.12 + (i * 0.6) / Math.max(1, nodes.length));
  return (
    <Shell dur={dur} accent={ac} title={title} caption={caption} reveal0={nodeCue(0)}>
      {links.map((lk, i) => {
        const a = byId[lk.a];
        const b = byId[lk.b];
        if (!a || !b) return null;
        const start = Math.max(nodeCue(indexOf[lk.a] ?? 0), nodeCue(indexOf[lk.b] ?? 0));
        const progress = beat(p, start, start + w(0.16, 1.2), "linear");
        return <Arrow key={`l${i}`} from={[a.x, a.y]} to={[b.x, b.y]} color={colors.edge} width={3} progress={progress} opacity={0.8} />;
      })}
      {nodes.map((n, i) => {
        const reveal = appear(p, nodeCue(i), nodeCue(i) + 0.1);
        return (
          <div key={n.id} style={{ opacity: reveal }}>
            <Card x={n.x} y={n.y} w={2.2} h={0.95} accent={colorFor(n)} glow={reveal * 0.8} fontPx={28}>
              {n.label}
            </Card>
          </div>
        );
      })}
    </Shell>
  );
};
