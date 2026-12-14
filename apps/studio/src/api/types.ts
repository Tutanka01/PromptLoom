// Mirror of the public Pydantic contracts in
// apps/video-api/src/video_api/schemas.py. Kept intentionally small: only the
// fields the UI reads or sends.

export type ProductionMode = "technical" | "editorial" | "cinematic";
export type QualityProfile = "draft" | "standard" | "high";
export type RenderEngine = "manim" | "remotion";
export type CaptionMode = "off" | "keywords" | "full";
export type AssetStrategy = "diagrams" | "hybrid" | "motion_first";

// The `status` field walks the pipeline (see production.py `_update`). It is
// both the lifecycle state and the coarse stage, so the UI keys the Stage Rail
// and the status pill off it.
export type JobStatus =
  | "queued"
  | "waiting_for_master"
  | "planning"
  | "generating_sources"
  | "voice_generation"
  | "render_final"
  | "assemble_final"
  | "visual_review"
  | "verify_final"
  // Legacy statuses from historical jobs still in the DB (the low-quality proxy
  // render was removed; the visual review now inspects the final render).
  | "render_low_quality"
  | "assemble_low_quality"
  | "verify_low_quality"
  | "completed"
  | "cancelled"
  | "failed_generation"
  | "failed_render"
  | "failed_quality"
  | "failed_visual_review"
  | "failed_stale"
  // Be tolerant of any future server-side status.
  | (string & {});

export interface ResearchOptions {
  enabled?: boolean | null;
  required?: boolean;
  max_sources?: number;
}

export interface VisualOptions {
  strategy?: AssetStrategy;
  allow_stock?: boolean | null;
  max_assets?: number;
}

// Appearance of a Remotion video (GET /v1/capabilities -> art_directions).
// "auto" lets the LLM choose the palette freely for the subject.
export type ArtDirection = "auto" | (string & {});

export interface ArtDirectionSwatch {
  bg: string;
  panel: string;
  text: string;
  accents: string[];
}

export interface ArtDirectionInfo {
  id: string;
  light: boolean;
  swatch: ArtDirectionSwatch;
}

export interface VideoCreateRequest {
  prompt: string;
  theme?: string | null;
  language?: string;
  languages?: string[] | null;
  target_duration_seconds?: number | null;
  quality_profile?: QualityProfile;
  render_engine?: RenderEngine | null;
  production_mode?: ProductionMode;
  research?: ResearchOptions;
  visuals?: VisualOptions;
  captions?: CaptionMode | null;
  // Narration voice id from GET /v1/voices. Omit for the engine default.
  voice?: string | null;
  // Uploaded source document (POST /v1/documents) the video explains.
  document_id?: string | null;
  // Omit (or "auto") to let the LLM choose; a palette id imposes it.
  art_direction?: ArtDirection;
  callback_url?: string | null;
}

// POST /v1/documents — an uploaded PDF, extracted server-side.
export interface DocumentFigureInfo {
  id: string;
  label: string;
  caption: string;
  page: number;
  width: number;
  height: number;
  regions: string[];
  image_url: string;
}

export interface DocumentSectionInfo {
  id: string;
  heading: string;
  page: number;
  chars: number;
}

export interface DocumentResponse {
  document_id: string;
  filename: string;
  title: string;
  page_count: number;
  pages_analyzed: number;
  char_count: number;
  abstract: string;
  sections: DocumentSectionInfo[];
  figures: DocumentFigureInfo[];
  warnings: string[];
  created_at: string;
}

// Engine families exposed by GET /v1/voices (qwen3 = qwen3-remote; moss covers moss + moss-remote).
export type VoiceEngine = "qwen3" | "kokoro" | "openai" | "moss" | "chatterbox" | (string & {});

export interface VoiceInfo {
  id: string;
  label: string;
  engine: VoiceEngine;
  // null = the voice covers every language the API accepts (voice cloning).
  languages: string[] | null;
  description: string;
  is_default: boolean;
}

export interface VoicesResponse {
  // Engine family under the standard profile.
  engine: VoiceEngine;
  // Effective family per quality profile (draft forces kokoro).
  engine_by_profile: Record<string, VoiceEngine>;
  voices: VoiceInfo[];
}

// Mirror of CapabilitiesResponse (GET /v1/capabilities): the effective
// deployment state the create form is built from.
export interface CapabilityFeature {
  available: boolean;
  provider: string | null;
}

export interface CapabilityRange {
  min: number;
  max: number;
  default: number;
}

export interface CapabilitiesResponse {
  engine: VoiceEngine;
  engine_by_profile: Record<string, VoiceEngine>;
  languages: { code: string; name: string }[];
  languages_by_profile: Record<string, string[]>;
  voice_selection_by_profile: Record<string, boolean>;
  render_engines: RenderEngine[];
  // Absent on APIs that predate appearance selection.
  art_directions?: ArtDirectionInfo[];
  features: {
    research: CapabilityFeature;
    stock_assets: CapabilityFeature;
    visual_review: CapabilityFeature;
  };
  limits: {
    prompt_max_chars: number;
    theme_max_chars: number;
    max_batch_languages: number;
    target_duration_seconds: CapabilityRange;
    research_max_sources: CapabilityRange;
    visuals_max_assets: CapabilityRange;
  };
  defaults: {
    production_mode: ProductionMode;
    caption_mode: CaptionMode;
    quality_profile: QualityProfile;
    render_engine: RenderEngine;
    art_direction?: ArtDirection;
  };
}

export interface BatchJobRef {
  job_id: string;
  language: string;
  is_primary: boolean;
  status_url: string;
}

export interface VideoCreateResponse {
  job_id: string;
  status_url: string;
  download_url?: string | null;
  batch_id?: string | null;
  jobs?: BatchJobRef[] | null;
}

export interface SubstepProgress {
  // "frames" (render), "segments" (TTS), "scenes" (per-scene codegen). Kept
  // loose so an API upgrade that adds a unit doesn't require a Studio release.
  unit: string;
  current: number;
  total: number;
  eta_seconds?: number | null;
}

export interface VideoStatus {
  job_id: string;
  status: JobStatus;
  language?: string | null;
  batch_id?: string | null;
  quality_profile?: string | null;
  render_engine?: string | null;
  production_mode?: string | null;
  // Requested appearance ("auto" or a palette id); the palette actually used
  // is in the report (appearance.effective).
  art_direction?: string | null;
  progress: number;
  current_step?: string | null;
  error_message?: string | null;
  download_url?: string | null;
  report_url?: string | null;
  // Repair loop visibility. `attempt_number` is 0 for the first run and
  // increments each time the pipeline retries after MotionQualityError /
  // VisualReviewError / render failure. `max_attempts` is the ceiling.
  // `last_repair_reason` carries the exception message that triggered the
  // current retry (null on the first attempt).
  attempt_number?: number | null;
  max_attempts?: number | null;
  last_repair_reason?: string | null;
  // Fine-grained progress inside `current_step`. Absent when the step
  // doesn't expose a counter (short steps, initial setup) — fall back to
  // `progress` in that case.
  substep?: SubstepProgress | null;
}

export interface VideoListResponse {
  jobs: VideoStatus[];
  limit: number;
  offset: number;
}

export interface BatchStatusResponse {
  batch_id: string;
  languages: string[];
  jobs: VideoStatus[];
}

export interface HealthResponse {
  status: "ok" | "degraded";
  checks: Record<string, string>;
}

// report.json is free-form; we render what we recognise and pretty-print the
// rest, so keep it loose.
export type VideoReport = Record<string, unknown>;
