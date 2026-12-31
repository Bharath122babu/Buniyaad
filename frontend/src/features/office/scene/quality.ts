// Quality tiers. Auto (the default) starts at Medium and steps up or down as drei's
// PerformanceMonitor sees the frame rate; a manual choice in the settings card sticks (kept in
// localStorage by the store). Low draws no post-processing and keeps the pixel ratio at 1.
export const QUALITY_TIERS = ["low", "medium", "high"] as const;
export type QualityTier = (typeof QUALITY_TIERS)[number];
export type QualitySetting = "auto" | QualityTier;
export const QUALITY_SETTINGS: readonly QualitySetting[] = ["auto", ...QUALITY_TIERS];

export interface QualityProfile {
  /** Device pixel ratio range for the canvas. */
  dpr: [number, number];
  /** Post-processing (bloom and the rest) on? */
  post: boolean;
  bloom: { intensity: number; threshold: number; smoothing: number; levels: number };
  /** A vignette and anti-aliasing pass on top of bloom. */
  vignette: boolean;
  multisampling: number;
  /** Extra point lights in the rooms. */
  roomLights: boolean;
  /** Dust in the window light, sparkles on packets. */
  sparkles: boolean;
}

export const QUALITY: Record<QualityTier, QualityProfile> = {
  low: { dpr: [1, 1], post: false, bloom: { intensity: 0, threshold: 1, smoothing: 0, levels: 0 }, vignette: false, multisampling: 0, roomLights: false, sparkles: false },
  medium: { dpr: [1, 1.25], post: true, bloom: { intensity: 0.75, threshold: 0.92, smoothing: 0.2, levels: 5 }, vignette: false, multisampling: 0, roomLights: false, sparkles: false },
  high: { dpr: [1, 2], post: true, bloom: { intensity: 1.0, threshold: 0.85, smoothing: 0.25, levels: 7 }, vignette: true, multisampling: 4, roomLights: true, sparkles: true },
};

export const AUTO_START: QualityTier = "medium";

/** One tier up or down, staying within Low and High. */
export function stepTier(t: QualityTier, dir: 1 | -1): QualityTier {
  const i = QUALITY_TIERS.indexOf(t) + dir;
  return QUALITY_TIERS[Math.max(0, Math.min(QUALITY_TIERS.length - 1, i))]!;
}

/** The tier in use: the manual choice, or what auto has stepped to. */
export const effectiveTier = (setting: QualitySetting, auto: QualityTier): QualityTier => (setting === "auto" ? auto : setting);

export const isQualitySetting = (v: unknown): v is QualitySetting => typeof v === "string" && (QUALITY_SETTINGS as readonly string[]).includes(v);
