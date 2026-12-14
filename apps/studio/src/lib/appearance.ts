// Display names for the video appearances (Remotion palettes) the API offers
// in GET /v1/capabilities -> art_directions. The server owns the list and the
// colours; this file only gives them French names. An id the Studio does not
// know yet keeps its raw id as label, so a new server palette still shows up.

import type { ArtDirectionInfo } from "../api/types";

const NAMES: Record<string, { label: string; description: string }> = {
  auto: {
    label: "Auto",
    description: "Le modèle choisit librement la palette selon le sujet et le ton.",
  },
  blueprint: { label: "Blueprint", description: "Sombre, bleu technique." },
  carbon: { label: "Carbone", description: "Sombre, gris neutres à fort contraste." },
  default: { label: "Académique", description: "Sombre, bleu nuit, accents vifs (look historique)." },
  forest: { label: "Forêt", description: "Sombre, verts naturels." },
  paper: { label: "Papier", description: "Clair, encre sur papier chaud." },
  plum: { label: "Prune", description: "Sombre, tons prune chauds." },
  synthwave: { label: "Synthwave", description: "Sombre, néons rétro." },
};

export function appearanceLabel(id: string | null | undefined): string {
  if (!id) return "—";
  return NAMES[id]?.label ?? id;
}

export function appearanceDescription(info: ArtDirectionInfo | "auto"): string {
  const id = info === "auto" ? "auto" : info.id;
  const known = NAMES[id]?.description;
  if (known) return known;
  return info !== "auto" && info.light ? "Palette claire." : "Palette sombre.";
}
