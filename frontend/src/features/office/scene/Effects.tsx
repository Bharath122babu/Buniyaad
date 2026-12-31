// Post-processing (@react-three/postprocessing, MIT, on pmndrs postprocessing, zlib): bloom on what
// is brighter than white — the working screens, signs, packets, tracks, beams, beacons and ceiling
// lights — on High a vignette, and last the ACES filmic tone mapping. Off on Low.
//
// Why the tone mapping is an effect: EffectComposer sets the renderer's toneMapping to
// NoToneMapping, and three.js never tone-maps a material drawn into a render target anyway, so
// without it Medium and High would lose the ACES look that Low gets from the canvas. Bloom picks
// what glows from the scene's linear (HDR) colours before that last pass, so it still blooms the
// same surfaces; `toneMapped={false}` on them matters on Low only, where it keeps them out of ACES.
import { Bloom, EffectComposer, ToneMapping, Vignette } from "@react-three/postprocessing";
import { ToneMappingMode } from "postprocessing";

import { QUALITY, type QualityTier } from "./quality";

export type EffectKind = "bloom" | "vignette" | "toneMapping";

/** The post-processing effects of a tier, in the order they run: tone mapping always last, none on Low. */
export function effectChain(tier: QualityTier): EffectKind[] {
  const q = QUALITY[tier];
  if (!q.post) return [];
  return ["bloom", ...(q.vignette ? (["vignette"] as const) : []), "toneMapping"];
}

export function Effects({ tier }: { tier: QualityTier }) {
  const q = QUALITY[tier];
  const chain = effectChain(tier);
  if (chain.length === 0) return null;
  return (
    <EffectComposer multisampling={q.multisampling}>
      {chain.map((kind) =>
        kind === "bloom" ? (
          <Bloom key={kind} mipmapBlur intensity={q.bloom.intensity} luminanceThreshold={q.bloom.threshold} luminanceSmoothing={q.bloom.smoothing} levels={q.bloom.levels} />
        ) : kind === "vignette" ? (
          <Vignette key={kind} offset={0.28} darkness={0.5} />
        ) : (
          <ToneMapping key={kind} mode={ToneMappingMode.ACES_FILMIC} />
        ),
      )}
    </EffectComposer>
  );
}
