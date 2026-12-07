// What the avatar shows over time, as pure functions of (view, event, now). The hook feeds them real
// events and the real clock; the tests feed them a fake one.
//
// Rules: success goes back to idle after 2 s, an error after 8 s, and a run that goes quiet for 60 s
// (the stream dropped, the server restarted) goes back to idle. A working pose stays on screen for at
// least 0.5 s before the next working pose replaces it, so two quick tool calls do not flash.
// Success and error are never delayed.

import { stateForEvent } from './mapping.ts';
import type { AgentEvent, AvatarState } from './types';

export const SUCCESS_MS = 2000;
export const ERROR_MS = 8000;
export const SILENCE_MS = 60000;
export const MIN_DWELL_MS = 500;

export interface AvatarView {
  state: AvatarState;
  // Plain words from the event's label; empty when idle.
  caption: string;
  // When this pose began (ms).
  at: number;
  // When the last event arrived (ms).
  heard: number;
  // A working pose waiting out the minimum dwell.
  pending: { state: AvatarState; caption: string } | null;
}

export const IDLE_VIEW: AvatarView = { state: 'idle', caption: '', at: 0, heard: 0, pending: null };

const WORKING: AvatarState[] = ['thinking', 'searching', 'reading', 'writing'];
const isWorking = (state: AvatarState) => WORKING.includes(state);

function show(view: AvatarView, state: AvatarState, caption: string, now: number): AvatarView {
  return { state, caption, at: state === view.state ? view.at : now, heard: view.heard, pending: null };
}

export function onEvent(view: AvatarView, event: AgentEvent, now: number): AvatarView {
  const target = stateForEvent(event);
  const heard = { ...view, heard: now };
  if (target === null) return heard; // e.g. a tool finishing: keep the pose and caption
  const caption = event.label ?? '';
  if (target === view.state) return { ...show(heard, target, caption, now), at: view.at };
  const settling = isWorking(view.state) && isWorking(target) && now - view.at < MIN_DWELL_MS;
  if (settling) return { ...heard, pending: { state: target, caption } };
  return show(heard, target, caption, now);
}

export function onTick(view: AvatarView, now: number): AvatarView {
  if (view.pending && now - view.at >= MIN_DWELL_MS) {
    return show(view, view.pending.state, view.pending.caption, now);
  }
  const age = now - view.at;
  if ((view.state === 'success' && age >= SUCCESS_MS) || (view.state === 'error' && age >= ERROR_MS)) {
    return { ...IDLE_VIEW, at: now, heard: view.heard };
  }
  if (isWorking(view.state) && now - view.heard >= SILENCE_MS) return { ...IDLE_VIEW, at: now, heard: view.heard };
  return view;
}

// Milliseconds until the view next needs a tick, or null when nothing is waiting.
export function nextWakeMs(view: AvatarView, now: number): number | null {
  const waits: number[] = [];
  if (view.pending) waits.push(view.at + MIN_DWELL_MS - now);
  if (view.state === 'success') waits.push(view.at + SUCCESS_MS - now);
  if (view.state === 'error') waits.push(view.at + ERROR_MS - now);
  if (isWorking(view.state)) waits.push(view.heard + SILENCE_MS - now);
  return waits.length ? Math.max(0, Math.min(...waits)) : null;
}
