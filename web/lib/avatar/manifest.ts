// The baked sheets' layout, written by web/avatar-src/bake.mjs next to the images.

import manifest from '../../public/avatar/manifest.json';
import type { AvatarState } from './types';

export interface SheetInfo {
  // Frames in the strip.
  frames: number;
  // Length of one loop.
  seconds: number;
  // The frame shown when motion is reduced.
  poster: number;
}

export const AVATAR_SHEETS = manifest.states as Record<AvatarState, SheetInfo>;
export const AVATAR_STATES = Object.keys(AVATAR_SHEETS) as AvatarState[];
export const sheetUrl = (state: AvatarState) => `/avatar/${state}.webp`;
