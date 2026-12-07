// The pure mapping from a stream event to an avatar pose. No timers and no React: the hook owns time
// (success back to idle, silence back to idle), so this stays trivial to test.

import type { AgentEvent, AvatarState } from './types';

export type ToolCategory = 'search' | 'read' | 'write' | 'other';

// Tool names are matched by their words, so a new Gmail tool lands in a sensible pose without an edit.
// Order matters: drafting and sending win over lookup words ("reply_to_thread" mentions a thread).
// Draft, reply and forward tools show 'writing'; the server never sends text_delta (replying to the
// user is not animated), so 'writing' only ever comes from these tools.
const WRITE = /(^|_)(create_draft|update_draft|reply|forward|send)(_|$)/i;
const SEARCH = /(^|_)(search|fetch|find|query)(_|$)/i;
const READ = /(^|_)(get|read|list|lookup|history|contacts|people|threads?)(_|$)/i;

export function toolCategory(tool?: string): ToolCategory {
  if (!tool) return 'other';
  if (WRITE.test(tool)) return 'write';
  if (SEARCH.test(tool)) return 'search';
  if (READ.test(tool)) return 'read';
  return 'other';
}

const POSE_FOR_CATEGORY: Record<ToolCategory, AvatarState> = {
  search: 'searching',
  read: 'reading',
  write: 'writing',
  other: 'thinking',
};

// The pose an event asks for, or null when it asks for none (a tool finishing leaves the pose as it is,
// so the avatar does not flicker between two tool calls).
export function stateForEvent(event: AgentEvent): AvatarState | null {
  switch (event.type) {
    case 'run_started':
    case 'thinking':
      return 'thinking';
    case 'tool_started':
      return POSE_FOR_CATEGORY[toolCategory(event.tool)];
    case 'tool_finished':
      return null;
    case 'text_delta':
      return 'writing';
    case 'run_finished':
      return 'success';
    case 'error':
      return 'error';
    default:
      return null;
  }
}
