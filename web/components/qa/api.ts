// Types and fetch helpers for the QA panel (activity feed, mock Gmail, state).

export type Stream = 'chat' | 'agent' | 'gmail' | 'llm' | 'trigger';

export interface ActivityRow {
  id: string;
  ts: string;
  turn: string | null;
  stream: Stream;
  actor: string;
  verb: string;
  object: string;
  status: string; // 'ok', 'error' or a source-specific status
  summary: string;
  background: boolean;
}

export interface TurnRollup {
  turn: string;
  started: string | null;
  ended: string | null;
  duration_s: number | null;
  kinds: string[];
  llm_calls: number;
  cost_usd: number;
  prompt_tokens: number;
  completion_tokens: number;
  errors: number;
  agents: string[];
  rows: number;
}

export interface ActivityPage {
  rows: ActivityRow[];
  turns: TurnRollup[];
  cursor: string;
  has_more: boolean;
  background: { shown: boolean; rows: number; gmail_calls: number; llm_calls: number; cost_usd: number };
}

export interface ActivityDetail {
  row: ActivityRow;
  detail: Record<string, any>;
  turn: TurnRollup | null;
}

export interface Person {
  name: string;
  email: string;
}

export interface Mailbox {
  email: string;
  name: string;
  from: string;
  is_user: boolean;
  inbox_unread: number; // vocab: allow V5 (unread INBOX label count)
}

export interface Folder {
  id: string;
  name: string;
  type: string;
  total: number;
  unread: number;
}

export interface ThreadSummary {
  id: string;
  subject: string;
  participants: Person[];
  snippet: string;
  message_count: number;
  unread: boolean;
  starred: boolean;
  label_names: string[];
  last_date: string;
  last_message_id: string;
}

export interface MailMessage {
  id: string;
  thread_id: string;
  from: Person;
  to: Person[];
  cc: Person[];
  subject: string;
  date: string;
  label_names: string[];
  unread: boolean;
  starred: boolean;
  text: string;
}

export interface MailThread {
  mailbox: string;
  id: string;
  subject: string;
  messages: MailMessage[];
}

export interface StatePart<T> {
  ok: boolean;
  data?: T;
  error?: string;
}

export interface AgentCard {
  name: string;
  status: string;
  summary: string;
  aliases: string[];
  entities: string[];
  use_count: number;
  created_at: string;
  last_used_at: string;
}

export interface Trigger {
  id: number;
  agent_name: string;
  payload: string;
  next_trigger: string | null;
  recurrence_rule: string | null;
  timezone: string | null;
  status: string;
  last_error: string | null;
}

export interface QaState {
  memory: StatePart<{ text: string }>;
  agents: StatePart<AgentCard[]>;
  triggers: StatePart<Trigger[]>;
}

export class HttpError extends Error {
  constructor(
    public status: number,
    message: string,
  ) {
    super(message);
  }
}

async function call<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`/api/py/${path}`, { cache: 'no-store', ...init });
  const text = await res.text();
  let body: any = {};
  try {
    body = text ? JSON.parse(text) : {};
  } catch {
    body = { detail: text };
  }
  if (!res.ok) {
    const detail = typeof body?.detail === 'string' ? body.detail : body?.error || JSON.stringify(body?.detail ?? body);
    throw new HttpError(res.status, detail || `Request failed (${res.status})`);
  }
  return body as T;
}

export const getJson = <T>(path: string) => call<T>(path);

export const postJson = <T>(path: string, payload: unknown) =>
  call<T>(path, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });

export const qs = (params: Record<string, string | number | boolean | undefined | null>) => {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value === undefined || value === null || value === '') continue;
    search.set(key, String(value));
  }
  const text = search.toString();
  return text ? `?${text}` : '';
};

export const clock = (iso: string | null | undefined) => {
  if (!iso) return '';
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? '' : d.toLocaleTimeString([], { hour12: false });
};

export const shortDate = (iso: string | null | undefined) => {
  if (!iso) return '';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return '';
  const today = new Date();
  return d.toDateString() === today.toDateString()
    ? d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })
    : d.toLocaleDateString([], { month: 'short', day: 'numeric' });
};

export const usd = (value: number | null | undefined) =>
  value ? (value < 0.01 ? `$${value.toFixed(4)}` : `$${value.toFixed(3)}`) : '$0';

export const personLabel = (p: Person | undefined) => (p ? (p.name && p.name !== p.email ? p.name : p.email) : '');

export const byTime = (a: ActivityRow, b: ActivityRow) => (a.ts < b.ts ? -1 : a.ts > b.ts ? 1 : a.id < b.id ? -1 : 1);
