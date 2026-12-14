import React from "react";
import { AbsoluteFill, useCurrentFrame, useVideoConfig } from "remotion";
import { fitText } from "../style/fit";
import { alpha, colors, fonts, fontSize, mu, mx, my, ON_DARK, shadows, WIDTH, HEIGHT } from "../style/tokens";

/**
 * Reusable visual primitives — the component library the generator composes.
 * Each maps closely to a helper in the reference `syscall_style.py`, but built
 * with CSS/SVG so it renders crisply and is trivial for an LLM to parameterize.
 */

const shadow = shadows.card;

/**
 * A label sized to its box: the largest font size in [min, max] at which the
 * text wraps into `maxLines` lines of `width` px (and fits `height`, if given).
 * Use it for every LLM-written label that sits in a fixed box — a fixed font
 * size eventually overflows the box or collides with a neighbour.
 */
export const FitText: React.FC<{
  text: string;
  width: number;
  height?: number;
  maxLines?: number;
  max: number;
  min?: number;
  weight?: number;
  family?: string;
  color?: string;
  align?: "left" | "center" | "right";
  lineHeight?: number;
  style?: React.CSSProperties;
}> = ({
  text,
  width,
  height,
  maxLines = 2,
  max,
  min,
  weight = 600,
  family = fonts.sans,
  color = colors.text,
  align = "center",
  lineHeight = 1.18,
  style,
}) => {
  const fit = fitText(text, { width, height, maxLines, max, min, weight, family, lineHeight });
  return (
    <div
      style={{
        width,
        color,
        fontFamily: family,
        fontSize: fit.fontSize,
        fontWeight: weight,
        lineHeight,
        textAlign: align,
        textWrap: maxLines > 1 ? "balance" : "nowrap",
        overflowWrap: "anywhere",
        ...style,
      }}
    >
      {text}
    </div>
  );
};

export const Background: React.FC = () => {
  // base + subtle top gradient + faint dot grid, matching make_background().
  const dots: React.ReactNode[] = [];
  for (let i = 0; i < 17; i++) {
    for (let j = 0; j < 9; j++) {
      dots.push(
        <circle
          key={`${i}-${j}`}
          cx={mx(i * 0.8 - 6.4)}
          cy={my(j * 0.8 - 3.2)}
          r={1.4}
          fill="#303848"
          opacity={0.25}
        />,
      );
    }
  }
  return (
    <AbsoluteFill style={{ backgroundColor: colors.bg }}>
      <AbsoluteFill
        style={{
          background: `linear-gradient(180deg, ${colors.bgTop} 0%, rgba(18,22,31,0) 45%)`,
        }}
      />
      <svg width={WIDTH} height={HEIGHT} style={{ position: "absolute" }}>
        {dots}
      </svg>
    </AbsoluteFill>
  );
};

// Scene title geometry. At rest the title is a compact heading anchored top-left
// (top-right in RTL): content, not the title, owns the frame. The band it
// leaves free starts at TITLE_STAGE_TOP (scenes lay out below it).
const KICKER_TOP = 44;
const KICKER_INSET = 96;
const KICKER_MAX = 46;
const HERO_MAX = 92;
const TICK = 6;
const TICK_GAP = 20;
export const TITLE_STAGE_TOP = 140;

const clamp01 = (v: number): number => Math.max(0, Math.min(1, v));
const smooth01 = (t: number): number => t * t * (3 - 2 * t);

/**
 * Scene title, always on ONE line (a long title shrinks instead of wrapping).
 *
 * `heroUntil` (frames) turns the opening of the scene into a title card: while
 * the narrator introduces the scene and nothing else is on screen yet, the title
 * is shown large and centred, then glides into its compact top-left place just
 * as the first visual appears at `heroUntil`. Below ~1.1 s of lead time the
 * title simply starts in place. The horizontal position uses
 * `paddingInlineStart`, so the same motion mirrors correctly in an RTL video.
 */
export const TitleBar: React.FC<{ label: string; opacity?: number; accent?: string; heroUntil?: number }> = ({
  label,
  opacity = 1,
  accent = colors.user,
  heroUntil = 0,
}) => {
  const frame = useCurrentFrame();
  const { fps } = useVideoConfig();
  const kicker = fitText(label, { width: WIDTH - 2 * KICKER_INSET - TICK - TICK_GAP, maxLines: 1, max: KICKER_MAX, min: 28, weight: 700 });
  const hero = fitText(label, { width: WIDTH - 280, maxLines: 1, max: HERO_MAX, min: kicker.fontSize, weight: 700 });
  const glide = Math.round(0.55 * fps);
  const hasHero = heroUntil >= 1.1 * fps && hero.fontSize > kicker.fontSize;
  const k = hasHero ? smooth01(clamp01((frame - (heroUntil - glide)) / glide)) : 1;
  const size = hero.fontSize + (kicker.fontSize - hero.fontSize) * k;
  // Width of the one-line title at `size` (text width scales with font size).
  const textW = kicker.fontSize > 0 ? (kicker.width / kicker.fontSize) * size : 0;
  const heroInset = Math.max(KICKER_INSET, (WIDTH - textW - TICK - TICK_GAP) / 2);
  const inset = heroInset + (KICKER_INSET - heroInset) * k;
  const heroTop = HEIGHT / 2 - size * 0.62;
  const top = heroTop + (KICKER_TOP - heroTop) * k;
  // A slow push while the title holds the frame keeps the card alive.
  const breathe = hasHero ? 1 + 0.025 * (1 - k) * clamp01(frame / Math.max(1, heroUntil)) : 1;
  return (
    <div
      style={{
        position: "absolute",
        left: 0,
        top,
        width: WIDTH,
        paddingInlineStart: inset,
        boxSizing: "border-box",
        display: "flex",
        alignItems: "center",
        gap: TICK_GAP,
        opacity,
        transform: breathe !== 1 ? `scale(${breathe})` : undefined,
      }}
    >
      <div style={{ width: TICK, height: size * 0.8, borderRadius: TICK / 2, background: accent, flexShrink: 0 }} />
      <div
        style={{
          color: colors.text,
          fontFamily: fonts.sans,
          fontSize: size,
          fontWeight: 700,
          lineHeight: 1.15,
          letterSpacing: "-0.01em",
          whiteSpace: "nowrap",
        }}
      >
        {label}
      </div>
    </div>
  );
};

type BoxProps = {
  x: number;
  y: number;
  w: number;
  h: number;
  accent?: string;
  fill?: string;
  radius?: number;
  opacity?: number;
  stroke?: string;
  strokeWidth?: number;
  glow?: number; // 0..1 focus glow strength
  children?: React.ReactNode;
  mono?: boolean;
  fontPx?: number;
};

/** Rounded card with a bottom accent line + drop shadow (shadowed_card). A
 * plain-string child is fitted to the card (shrinks/wraps, never overflows). */
export const Card: React.FC<BoxProps> = ({
  x,
  y,
  w,
  h,
  accent = colors.user,
  fill = colors.panel,
  radius = 0.14,
  opacity = 1,
  stroke = colors.edge,
  strokeWidth = 2,
  glow = 0,
  children,
  mono = false,
  fontPx = fontSize.body,
}) => (
  <div
    style={{
      position: "absolute",
      left: mx(x) - mu(w) / 2,
      top: my(y) - mu(h) / 2,
      width: mu(w),
      height: mu(h),
      borderRadius: mu(radius),
      background: fill,
      border: `${strokeWidth}px solid ${stroke}`,
      boxShadow:
        glow > 0
          ? `${shadow}, 0 0 ${18 + glow * 26}px ${glow * 7}px ${alpha(accent, 0.4)}`
          : shadow,
      opacity,
      display: "flex",
      alignItems: "center",
      justifyContent: "center",
      color: colors.text,
      fontFamily: mono ? fonts.mono : fonts.sans,
      fontSize: fontPx,
      fontWeight: 600,
      textAlign: "center",
      whiteSpace: "pre-line",
      lineHeight: 1.15,
      boxSizing: "border-box",
    }}
  >
    {typeof children === "string" ? (
      <FitText
        text={children}
        width={mu(w) - 28}
        height={mu(h) - 18}
        maxLines={3}
        max={fontPx}
        min={Math.min(fontPx, 14)}
        family={mono ? fonts.mono : fonts.sans}
        lineHeight={1.15}
      />
    ) : (
      children
    )}
    <div
      style={{
        position: "absolute",
        bottom: mu(0.04),
        left: "12%",
        right: "12%",
        height: 3,
        background: accent,
        opacity: 0.9,
        borderRadius: 2,
      }}
    />
  </div>
);

/** Monospace, darker card for code/registers (code_card). The card stays dark
 * in every theme, so its text uses the ON_DARK colours (CSS variables inherit
 * through the wrapper to the absolutely-positioned card). */
export const CodeCard: React.FC<BoxProps> = (props) => (
  <div style={ON_DARK}>
    <Card
      {...props}
      fill={props.fill ?? "#111722"}
      radius={props.radius ?? 0.1}
      mono
      fontPx={props.fontPx ?? fontSize.code}
    />
  </div>
);

export const Pill: React.FC<{
  x: number;
  y: number;
  w: number;
  label: string;
  color: string;
  opacity?: number;
}> = ({ x, y, w, label, color, opacity = 1 }) => (
  <div
    style={{
      position: "absolute",
      left: mx(x) - mu(w) / 2,
      top: my(y) - mu(0.24),
      width: mu(w),
      height: mu(0.48),
      borderRadius: mu(0.2),
      background: colors.panel2,
      border: `2px solid ${color}`,
      opacity,
      display: "flex",
      alignItems: "center",
      justifyContent: "center",
      color: colors.text,
      fontFamily: fonts.sans,
      fontSize: 19,
      fontWeight: 700,
      boxSizing: "border-box",
    }}
  >
    {label}
  </div>
);

/** Concentric-circle kernel badge (kernel_badge). */
export const KernelBadge: React.FC<{
  x: number;
  y: number;
  label?: string;
  scale?: number;
  opacity?: number;
  glow?: number;
}> = ({ x, y, label = "KERNEL", scale = 1, opacity = 1, glow = 0 }) => {
  const r = mu(1.02) * scale;
  return (
    <div
      style={{
        position: "absolute",
        left: mx(x) - r,
        top: my(y) - r,
        width: r * 2,
        height: r * 2,
        borderRadius: "50%",
        border: `5px solid ${colors.kernel}`,
        opacity,
        boxShadow: glow > 0 ? `0 0 ${20 + glow * 30}px ${glow * 8}px ${alpha(colors.kernel, 0.4)}` : shadow,
        display: "flex",
        alignItems: "center",
        justifyContent: "center",
        boxSizing: "border-box",
      }}
    >
      <div
        style={{
          width: r * 1.35,
          height: r * 1.35,
          borderRadius: "50%",
          border: `2px solid ${colors.kernel}`,
          background: alpha(colors.kernel, 0.14),
          display: "flex",
          alignItems: "center",
          justifyContent: "center",
          color: colors.kernel,
          fontFamily: fonts.sans,
          fontSize: 24 * scale,
          fontWeight: 700,
          textAlign: "center",
          whiteSpace: "pre-line",
          lineHeight: 1.1,
        }}
      >
        {label}
      </div>
    </div>
  );
};

export const HardwareBox: React.FC<{
  x: number;
  y: number;
  w: number;
  h: number;
  icon: string;
  label: string;
  opacity?: number;
}> = ({ x, y, w, h, icon, label, opacity = 1 }) => (
  <div
    style={{
      position: "absolute",
      left: mx(x) - mu(w) / 2,
      top: my(y) - mu(h) / 2,
      width: mu(w),
      height: mu(h),
      borderRadius: mu(0.12),
      background: colors.panel2,
      border: `2px solid ${colors.edge}`,
      boxShadow: shadow,
      opacity,
      display: "flex",
      flexDirection: "column",
      alignItems: "center",
      justifyContent: "center",
      gap: 6,
      boxSizing: "border-box",
    }}
  >
    <div style={{ color: colors.kernel, fontFamily: fonts.sans, fontSize: 28, fontWeight: 700 }}>
      {icon}
    </div>
    <div style={{ color: colors.text, fontFamily: fonts.sans, fontSize: 19 }}>{label}</div>
    <div
      style={{
        position: "absolute",
        bottom: mu(0.04),
        left: "12%",
        right: "12%",
        height: 3,
        background: colors.hardware,
        borderRadius: 2,
      }}
    />
  </div>
);

export const Zone: React.FC<{
  x: number;
  y: number;
  w: number;
  h: number;
  color: string;
  fill: string;
  opacity?: number;
  strokeWidth?: number;
  label?: string;
  labelPos?: "top" | "inside-tl";
}> = ({ x, y, w, h, color, fill, opacity = 1, strokeWidth = 2, label, labelPos = "top" }) => (
  <>
    <div
      style={{
        position: "absolute",
        left: mx(x) - mu(w) / 2,
        top: my(y) - mu(h) / 2,
        width: mu(w),
        height: mu(h),
        borderRadius: mu(0.16),
        background: fill,
        border: `${strokeWidth}px solid ${color}`,
        opacity,
        boxSizing: "border-box",
      }}
    />
    {label && labelPos === "top" && (
      <div
        style={{
          position: "absolute",
          left: 0,
          width: WIDTH,
          top: my(y + h / 2) - mu(0.5),
          textAlign: "center",
          color,
          fontFamily: fonts.sans,
          fontSize: fontSize.caption,
          fontWeight: 700,
          opacity,
        }}
      >
        {label}
      </div>
    )}
    {label && labelPos === "inside-tl" && (
      <div
        style={{
          position: "absolute",
          left: mx(x - w / 2) + mu(0.5),
          top: my(y + h / 2) + mu(0.35),
          color,
          fontFamily: fonts.sans,
          fontSize: fontSize.h2,
          fontWeight: 700,
          opacity,
        }}
      >
        {label}
      </div>
    )}
  </>
);

/** SVG arrow between two Manim points, with optional draw progress 0..1. */
export const Arrow: React.FC<{
  from: [number, number];
  to: [number, number];
  color: string;
  width?: number;
  progress?: number;
  dashed?: boolean;
  opacity?: number;
}> = ({ from, to, color, width = 3.5, progress = 1, dashed = false, opacity = 1 }) => {
  const x1 = mx(from[0]);
  const y1 = my(from[1]);
  const x2f = mx(to[0]);
  const y2f = my(to[1]);
  const x2 = x1 + (x2f - x1) * progress;
  const y2 = y1 + (y2f - y1) * progress;
  // Coordinate-based id (not colour-based): `color` may be a `var(--c-*)` token,
  // which is not a valid SVG id/URL fragment.
  const id = `arrow-${Math.round(x1)}-${Math.round(y1)}-${Math.round(x2f)}-${Math.round(y2f)}`;
  return (
    <svg width={WIDTH} height={HEIGHT} style={{ position: "absolute", overflow: "visible", opacity }}>
      <defs>
        <marker id={id} markerWidth="10" markerHeight="10" refX="7" refY="3" orient="auto" markerUnits="strokeWidth">
          <path d="M0,0 L7,3 L0,6 Z" style={{ fill: color }} />
        </marker>
      </defs>
      <line
        x1={x1}
        y1={y1}
        x2={x2}
        y2={y2}
        style={{ stroke: color }}
        strokeWidth={width}
        strokeDasharray={dashed ? "10 8" : undefined}
        markerEnd={progress > 0.85 ? `url(#${id})` : undefined}
      />
    </svg>
  );
};

export const Terminal: React.FC<{
  x: number;
  y: number;
  w: number;
  h: number;
  text: string;
  typed?: number; // 0..1 fraction of text revealed
  opacity?: number;
}> = ({ x, y, w, h, text, typed = 1, opacity = 1 }) => {
  const shown = text.slice(0, Math.ceil(text.length * typed));
  return (
    <div
      style={{
        position: "absolute",
        left: mx(x) - mu(w) / 2,
        top: my(y) - mu(h) / 2,
        width: mu(w),
        height: mu(h),
        borderRadius: mu(0.16),
        ...ON_DARK,
        background: "#101722",
        border: `2px solid ${colors.user}`,
        opacity,
        display: "flex",
        alignItems: "center",
        paddingLeft: mu(0.4),
        color: colors.text,
        fontFamily: fonts.mono,
        fontSize: fontSize.code + 4,
        boxSizing: "border-box",
        // Shell/terminal output stays LTR in RTL videos (see CodeBlock).
        direction: "ltr",
      }}
    >
      {shown}
      <span
        style={{
          display: "inline-block",
          width: 10,
          height: fontSize.code + 6,
          marginLeft: 6,
          background: colors.user,
        }}
      />
    </div>
  );
};

/** A red ✕ cross mark centered at a Manim point. */
export const CrossMark: React.FC<{ x: number; y: number; size?: number; opacity?: number }> = ({
  x,
  y,
  size = 0.44,
  opacity = 1,
}) => (
  <div
    style={{
      position: "absolute",
      left: mx(x) - mu(size) / 2,
      top: my(y) - mu(size) / 2,
      width: mu(size),
      height: mu(size),
      opacity,
      color: colors.danger,
      fontSize: mu(size),
      lineHeight: `${mu(size)}px`,
      fontWeight: 900,
      textAlign: "center",
    }}
  >
    ✕
  </div>
);

export const Caption: React.FC<{
  x: number;
  y: number;
  label: string;
  color: string;
  size?: number;
  bold?: boolean;
  opacity?: number;
  width?: number;
}> = ({ x, y, label, color, size = fontSize.caption, bold = true, opacity = 1, width = 6 }) => (
  // At most two balanced lines: a long caption shrinks a little first.
  <div
    style={{
      position: "absolute",
      left: mx(x) - mu(width) / 2,
      top: my(y) - size / 2,
      width: mu(width),
      textAlign: "center",
      color,
      fontFamily: fonts.sans,
      fontSize: fitText(label, { width: mu(width), maxLines: 2, max: size, min: Math.round(size * 0.78), weight: bold ? 700 : 400 }).fontSize,
      fontWeight: bold ? 700 : 400,
      lineHeight: 1.2,
      textWrap: "balance",
      opacity,
    }}
  >
    {label}
  </div>
);
