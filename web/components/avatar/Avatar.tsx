'use client';

import clsx from 'clsx';
import { useEffect } from 'react';
import type { CSSProperties } from 'react';
import { AVATAR_SHEETS, AVATAR_STATES, sheetUrl } from '../../lib/avatar/manifest';
import type { AvatarState } from '../../lib/avatar/types';

// The assistant's avatar: a pre-rendered 3D clip per state, played with plain CSS (see globals.css,
// .avatar-sprite). A pure function of its props; useAgentEvents decides the state and the words.
// Under prefers-reduced-motion it shows a still pose instead of the loop.

interface AvatarProps {
  state: AvatarState;
  // Plain words for what is going on; empty when idle. Read out politely when it changes.
  caption?: string;
  // 'inline' is a small figure with a caption beside it; 'banner' is a larger one whose caption is
  // always visible and which shows a quiet line when idle (for a strip at the top of the chat).
  variant?: 'inline' | 'banner';
  className?: string;
}

const IDLE_TEXT = 'Standing by'; // shown when idle in the banner; never announced

export function Avatar({ state, caption = '', variant = 'inline', className }: AvatarProps) {
  const banner = variant === 'banner';
  // Fetch every clip once, so a change of pose never waits on the network.
  useEffect(() => {
    for (const s of AVATAR_STATES) new Image().src = sheetUrl(s);
  }, []);

  const sheet = AVATAR_SHEETS[state];
  const style = {
    '--frames': sheet.frames,
    '--poster': sheet.poster,
    '--loop': `${sheet.seconds}s`,
    backgroundImage: `url(${sheetUrl(state)})`,
  } as CSSProperties;

  return (
    <div className={clsx('flex items-center', banner ? 'gap-4' : 'gap-2', className)}>
      <div
        role="img"
        aria-label={caption ? `Assistant avatar: ${caption}` : 'Assistant avatar'}
        data-state={state}
        className={clsx('avatar-sprite shrink-0', banner && 'avatar-sprite--lg')}
        style={style}
      />
      {/* The live region stays mounted; only its text changes (and fades in). Below the sm breakpoint
          it is for screen readers only (inline variant), so a header stays short on a phone. */}
      <span
        aria-live="polite"
        className={clsx(
          banner ? 'text-base font-medium text-gray-900' : 'sr-only text-sm text-gray-500 sm:not-sr-only',
        )}
      >
        <span key={caption} className="avatar-caption">
          {caption}
        </span>
      </span>
      {banner && !caption && (
        <span aria-hidden="true" className="text-base text-gray-400">
          {IDLE_TEXT}
        </span>
      )}
    </div>
  );
}
