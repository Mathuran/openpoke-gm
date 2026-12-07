// Shared avatar types. server/models/avatar.py mirrors these unions;
// server/models/test_avatar.py fails if the two drift apart.
//
// An AgentEvent is a signal for the UI only: it says what background work is going on, never what
// is in the mail. The avatar shows the work of the background helpers, not replies to the user.

export type AgentEventType =
  | 'run_started'
  | 'thinking'
  | 'tool_started'
  | 'tool_finished'
  | 'text_delta'
  | 'run_finished'
  | 'error';

export type AvatarState = 'idle' | 'thinking' | 'searching' | 'reading' | 'writing' | 'success' | 'error';

export interface AgentEvent {
  // Decimal counter as a string; the stream's Last-Event-ID.
  id: string;
  // ISO-8601 UTC, like the activity feed's rows.
  ts: string;
  type: AgentEventType;
  // Internal tool name, used only to pick a pose. Never shown to the user.
  tool?: string;
  // Plain words for the caption, e.g. "Searching your inbox…".
  label?: string;
  // Reserved for a streamed draft. The server does not send it today (a reply to the user is not animated).
  text?: string;
}

// Words in a caption or aria-label that the rest of the app keeps out of anything the user sees.
export const HIDDEN_WORDS = ['agent', 'sub-agent', 'tool', 'roster', 'calendar'] as const;
