import type { ReactNode } from "react";
import { Sparkles } from "lucide-react";
import type { ArtDirectionInfo } from "../../api/types";
import { appearanceDescription, appearanceLabel } from "../../lib/appearance";
import { cn } from "../../lib/cn";

// Appearance of the video (Remotion palette). "auto" lets the LLM choose; any
// other tile imposes that palette. Tiles are a miniature scene painted with the
// palette's real colours (served by GET /v1/capabilities), in server order —
// alphabetical, so no palette is featured.
export function AppearancePicker({
  options,
  value,
  onChange,
  disabled = false,
}: {
  options: ArtDirectionInfo[];
  value: string;
  onChange: (id: string) => void;
  disabled?: boolean;
}) {
  return (
    <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
      <Tile
        active={value === "auto"}
        disabled={disabled}
        onClick={() => onChange("auto")}
        label={appearanceLabel("auto")}
        title={appearanceDescription("auto")}
        tag="le modèle choisit"
        preview={<AutoPreview options={options} />}
      />
      {options.map((opt) => (
        <Tile
          key={opt.id}
          active={value === opt.id}
          disabled={disabled}
          onClick={() => onChange(opt.id)}
          label={appearanceLabel(opt.id)}
          title={appearanceDescription(opt)}
          tag={opt.light ? "clair" : "sombre"}
          preview={<PalettePreview info={opt} />}
        />
      ))}
    </div>
  );
}

function Tile({
  active,
  disabled,
  onClick,
  label,
  title,
  tag,
  preview,
}: {
  active: boolean;
  disabled: boolean;
  onClick: () => void;
  label: string;
  title: string;
  tag: string;
  preview: ReactNode;
}) {
  return (
    <button
      type="button"
      disabled={disabled}
      onClick={onClick}
      title={title}
      aria-pressed={active}
      className={cn(
        "flex flex-col gap-1.5 rounded-lg border bg-surface p-1.5 text-left transition-colors",
        active ? "border-brand ring-2 ring-brand/30" : "border-border hover:border-border-strong",
        disabled && "cursor-not-allowed opacity-40 hover:border-border",
      )}
    >
      <div className="aspect-video w-full overflow-hidden rounded-md ring-1 ring-black/5">{preview}</div>
      <div className="flex items-baseline justify-between gap-2 px-1 pb-0.5">
        <span className={cn("text-[13px] font-medium", active ? "text-ink" : "text-muted")}>{label}</span>
        <span className="font-mono text-[10px] text-faint">{tag}</span>
      </div>
    </button>
  );
}

// A tiny scene: compact title with its accent tick, a card, accent dots.
function PalettePreview({ info }: { info: ArtDirectionInfo }) {
  const { bg, panel, text, accents } = info.swatch;
  return (
    <div className="relative h-full w-full" style={{ background: bg }}>
      <div className="absolute left-[8%] top-[12%] flex items-center gap-[4%]" style={{ width: "60%" }}>
        <span className="h-2.5 w-[3px] rounded-full" style={{ background: accents[0] }} />
        <span className="h-1.5 flex-1 rounded-full opacity-90" style={{ background: text }} />
      </div>
      <div
        className="absolute left-[8%] top-[38%] flex h-[42%] w-[52%] flex-col justify-center gap-[10%] rounded-[4px] px-[6%]"
        style={{ background: panel, boxShadow: `inset 0 -2px 0 ${accents[1]}` }}
      >
        <span className="h-1 w-[80%] rounded-full opacity-80" style={{ background: text }} />
        <span className="h-1 w-[55%] rounded-full opacity-50" style={{ background: text }} />
      </div>
      <div className="absolute right-[8%] top-[40%] grid grid-cols-2 gap-1">
        {accents.map((color) => (
          <span key={color} className="size-2.5 rounded-full" style={{ background: color }} />
        ))}
      </div>
    </div>
  );
}

// "Auto": the palettes side by side, the model picks one.
function AutoPreview({ options }: { options: ArtDirectionInfo[] }) {
  return (
    <div className="relative flex h-full w-full">
      {options.map((opt) => (
        <span key={opt.id} className="h-full flex-1" style={{ background: opt.swatch.bg }} />
      ))}
      <span className="absolute inset-0 flex items-center justify-center">
        <span className="flex size-7 items-center justify-center rounded-full bg-surface/90 text-brand shadow-sm">
          <Sparkles className="size-3.5" />
        </span>
      </span>
    </div>
  );
}
