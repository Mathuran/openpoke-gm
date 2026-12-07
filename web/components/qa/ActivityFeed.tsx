'use client';

import clsx from 'clsx';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  type ActivityDetail,
  type ActivityPage,
  type ActivityRow,
  HttpError,
  type TurnRollup,
  clock,
  getJson,
  qs,
  usd,
} from './api';

// L0: one line per row, grouped by turn (newest turn first) under a divider that says what woke
// it and what it cost. L1: click a row to expand it in place. L2: "Show prompt" on an LLM row.

const POLL_MS = 1000;
const KEEP_ROWS = 3000;

const STREAM_DOT: Record<string, string> = {
  chat: 'bg-sky-500',
  agent: 'bg-violet-500',
  gmail: 'bg-rose-500',
  llm: 'bg-gray-400',
  trigger: 'bg-emerald-500',
};

const KIND_CHIP: Record<string, string> = {
  user: 'bg-sky-50 text-sky-700 ring-sky-200',
  agent: 'bg-violet-50 text-violet-700 ring-violet-200',
  watcher: 'bg-amber-50 text-amber-700 ring-amber-200',
  trigger: 'bg-emerald-50 text-emerald-700 ring-emerald-200',
  heartbeat: 'bg-gray-50 text-gray-600 ring-gray-200',
};

const byTime = (a: ActivityRow, b: ActivityRow) => (a.ts < b.ts ? -1 : a.ts > b.ts ? 1 : a.id < b.id ? -1 : 1);

function useActivity(background: boolean, resetKey: number) {
  const [rows, setRows] = useState<Map<string, ActivityRow>>(new Map());
  const [turns, setTurns] = useState<Map<string, TurnRollup>>(new Map());
  const [hidden, setHidden] = useState<ActivityPage['background'] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const cursor = useRef<string | null>(null);

  useEffect(() => {
    let stopped = false;
    let timer: number | undefined;
    cursor.current = null;
    setRows(new Map());
    setTurns(new Map());

    const apply = (page: ActivityPage, fresh: boolean) => {
      setRows((prev) => {
        const next = fresh ? new Map<string, ActivityRow>() : new Map(prev);
        for (const r of page.rows) next.set(r.id, r);
        if (next.size > KEEP_ROWS) {
          const drop = Array.from(next.values())
            .sort(byTime)
            .slice(0, next.size - KEEP_ROWS);
          for (const r of drop) next.delete(r.id);
        }
        return next;
      });
      if (page.turns.length || fresh) {
        setTurns((prev) => {
          const next = fresh ? new Map<string, TurnRollup>() : new Map(prev);
          for (const t of page.turns) next.set(t.turn, t);
          return next;
        });
      }
      setHidden(page.background);
    };

    const poll = async () => {
      let again = false;
      try {
        const fresh = cursor.current === null;
        const page = await getJson<ActivityPage>(
          `activity${qs({ after: cursor.current, limit: 500, background: background ? 1 : undefined })}`,
        );
        if (stopped) return;
        apply(page, fresh);
        cursor.current = page.cursor;
        again = page.has_more && !fresh;
        setError(null);
      } catch (err: any) {
        if (stopped) return;
        // A cleared history invalidates the cursor: start over from the latest rows.
        if (err instanceof HttpError && err.status === 400) cursor.current = null;
        setError(err?.message || 'Failed to load activity');
      }
      if (!stopped) timer = window.setTimeout(() => void poll(), again ? 0 : POLL_MS);
    };

    void poll();
    return () => {
      stopped = true;
      window.clearTimeout(timer);
    };
  }, [background, resetKey]);

  return { rows, turns, hidden, error };
}

interface Group {
  key: string;
  turnId: string | null;
  turn: TurnRollup | null;
  rows: ActivityRow[];
}

function groupByTurn(rows: ActivityRow[], turns: Map<string, TurnRollup>): Group[] {
  const groups: Group[] = [];
  for (const row of rows) {
    const last = groups[groups.length - 1];
    const turnId = row.turn ?? null;
    if (last?.turnId === turnId) {
      last.rows.push(row);
    } else {
      groups.push({
        key: turnId ?? `none-${row.id}`,
        turnId,
        turn: turnId ? (turns.get(turnId) ?? null) : null,
        rows: [row],
      });
    }
  }
  return groups.reverse();
}

interface ActivityFeedProps {
  resetKey: number;
  onOpenThread: (threadId: string) => void;
}

export function ActivityFeed({ resetKey, onOpenThread }: ActivityFeedProps) {
  const [background, setBackground] = useState(false);
  const { rows, turns, hidden, error } = useActivity(background, resetKey);
  const [open, setOpen] = useState<string | null>(null);

  const groups = useMemo(() => groupByTurn(Array.from(rows.values()).sort(byTime), turns), [rows, turns]);
  const toggle = useCallback((id: string) => setOpen((cur) => (cur === id ? null : id)), []);

  return (
    <div className="flex h-full flex-col">
      <div className="flex items-center justify-between border-b border-gray-100 px-3 py-1.5 text-xs text-gray-500">
        <span>{rows.size} rows · newest turn first</span>
        <label
          className="flex cursor-pointer items-center gap-1.5"
          title="The important email watcher's mailbox polls and classifier calls"
        >
          <input type="checkbox" checked={background} onChange={(e) => setBackground(e.target.checked)} />
          watcher polls{hidden && !background ? ` (${hidden.rows} hidden)` : ''}
        </label>
      </div>
      {error && <div className="bg-red-50 px-3 py-1.5 text-xs text-red-700">{error}</div>}
      <div className="flex-1 overflow-y-auto font-mono text-[12px] leading-5">
        {groups.length === 0 && !error && (
          <p className="p-6 text-center font-sans text-sm text-gray-500">
            Nothing yet. Send a chat message or an email from the Mail tab.
          </p>
        )}
        {groups.map((group) => (
          <section key={group.key}>
            <TurnDivider group={group} />
            {group.rows.map((row) => (
              <FeedRow key={row.id} row={row} open={open === row.id} onToggle={toggle} onOpenThread={onOpenThread} />
            ))}
          </section>
        ))}
      </div>
    </div>
  );
}

function TurnDivider({ group }: { group: Group }) {
  const t = group.turn;
  if (!group.turnId) {
    return (
      <div className="sticky top-0 z-10 border-y border-gray-100 bg-gray-50/95 px-3 py-1 font-sans text-[11px] text-gray-400">
        outside a turn
      </div>
    );
  }
  if (!t) {
    return (
      <div className="sticky top-0 z-10 border-y border-gray-200 bg-gray-50/95 px-3 py-1 font-sans text-[11px] text-gray-500">
        turn {group.turnId.slice(-6)}
      </div>
    );
  }
  return (
    <div className="sticky top-0 z-10 flex flex-wrap items-center gap-1.5 border-y border-gray-200 bg-gray-50/95 px-3 py-1 font-sans text-[11px] text-gray-600">
      <span className="font-medium text-gray-700">turn {clock(t.started)}</span>
      {t.kinds.map((k) => (
        <span key={k} className={clsx('rounded-full px-1.5 ring-1 ring-inset', KIND_CHIP[k] || KIND_CHIP.heartbeat)}>
          {k}
        </span>
      ))}
      <span>
        · {t.llm_calls} call{t.llm_calls === 1 ? '' : 's'} ·{' '}
        {t.duration_s != null ? `${t.duration_s.toFixed(1)} s` : '…'} · {usd(t.cost_usd)}
      </span>
      {t.agents.length > 0 && <span className="truncate text-gray-500">· {t.agents.join(', ')}</span>}
      {t.errors > 0 && (
        <span className="font-medium text-red-600">
          · {t.errors} error{t.errors === 1 ? '' : 's'}
        </span>
      )}
      <span className="ml-auto text-gray-400">{t.turn.slice(-6)}</span>
    </div>
  );
}

const actorLabel = (row: ActivityRow) => {
  if (row.stream === 'llm') return row.actor === 'interaction' ? 'interaction agent' : row.actor;
  if (row.stream === 'chat') return row.actor === 'user' ? 'you' : row.actor;
  return row.actor;
};

const verbLabel = (row: ActivityRow) => {
  if (row.stream === 'llm') return 'llm';
  if (/^[A-Z_]+$/.test(row.verb) && !row.verb.startsWith('GMAIL_')) return row.verb.toLowerCase().replace(/_/g, ' ');
  return row.verb;
};

const rowText = (row: ActivityRow) => {
  if (row.stream === 'gmail' && row.object && !row.summary.includes(row.object)) return `${row.object} ${row.summary}`;
  return row.summary || row.object;
};

interface FeedRowProps {
  row: ActivityRow;
  open: boolean;
  onToggle: (id: string) => void;
  onOpenThread: (threadId: string) => void;
}

function FeedRow({ row, open, onToggle, onOpenThread }: FeedRowProps) {
  const failed = row.status !== 'ok';
  return (
    <div className={clsx('border-b border-gray-50', open && 'bg-brand-50/40')}>
      <button
        type="button"
        onClick={() => onToggle(row.id)}
        className={clsx(
          'flex w-full items-center gap-2 px-3 py-0.5 text-left hover:bg-gray-50',
          failed && 'text-red-700',
          row.background && 'opacity-60',
        )}
      >
        <span className="shrink-0 text-gray-400">{clock(row.ts)}</span>
        <span
          className={clsx('h-1.5 w-1.5 shrink-0 rounded-full', STREAM_DOT[row.stream] || 'bg-gray-300')}
          title={row.stream}
        />
        <span className="max-w-[11rem] shrink-0 truncate font-medium" title={row.actor}>
          {actorLabel(row)}
        </span>
        <span
          className={clsx(
            'shrink-0',
            row.stream === 'gmail' ? 'text-rose-700' : 'text-gray-500',
            failed && 'text-red-700',
          )}
        >
          {verbLabel(row)}
        </span>
        <span className="min-w-0 flex-1 truncate text-gray-600" title={rowText(row)}>
          {rowText(row)}
        </span>
        <span className={clsx('shrink-0', failed ? 'text-red-600' : 'text-emerald-600')}>
          {failed ? '✗' : row.stream === 'gmail' ? '✓' : ''}
        </span>
      </button>
      {open && <RowDetail id={row.id} onOpenThread={onOpenThread} />}
    </div>
  );
}

const pretty = (value: unknown): string => {
  if (value === null || value === undefined) return '';
  if (typeof value === 'string') {
    const trimmed = value.trim();
    if (trimmed.startsWith('{') || trimmed.startsWith('[')) {
      try {
        return JSON.stringify(JSON.parse(trimmed), null, 2);
      } catch {
        return value;
      }
    }
    return value;
  }
  return JSON.stringify(value, null, 2);
};

const THREAD_ID = /thread[_ ]?id[^0-9a-f]{0,14}([0-9a-f]{16})/i;

function RowDetail({ id, onOpenThread }: { id: string; onOpenThread: (threadId: string) => void }) {
  const [data, setData] = useState<ActivityDetail | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [showPrompt, setShowPrompt] = useState(false);

  useEffect(() => {
    let live = true;
    getJson<ActivityDetail>(`activity/${encodeURIComponent(id)}`)
      .then((d) => live && setData(d))
      .catch((err) => live && setError(err?.message || 'Failed to load'));
    return () => {
      live = false;
    };
  }, [id]);

  if (error) return <div className="px-8 py-2 font-sans text-xs text-red-600">{error}</div>;
  if (!data) return <div className="px-8 py-2 font-sans text-xs text-gray-400">loading…</div>;

  const d = data.detail || {};
  const threadId = THREAD_ID.exec(JSON.stringify(d))?.[1];

  return (
    <div className="space-y-2 px-8 pb-3 pt-1 font-sans text-xs text-gray-700">
      {threadId && (
        <button type="button" className="text-brand-900 underline" onClick={() => onOpenThread(threadId)}>
          Open thread {threadId} in Mail
        </button>
      )}
      {d.kind === 'chat' && (
        <Block
          label={d.inbound_kind ? `text · woke the interaction agent as ${d.inbound_kind}` : 'text'}
          value={d.text}
          plain
        />
      )}
      {d.kind === 'agent' && (
        <>
          {d.tool && <Field label="tool" value={d.tool} />}
          {d.args_logged !== undefined && <Block label="args (as logged)" value={pretty(d.args_logged)} />}
          {d.text !== undefined && <Block label="text" value={d.text} plain />}
          {d.result !== undefined && <Block label="result" value={pretty(d.result)} />}
          {Array.isArray(d.tool_log) && d.tool_log.length > 0 && (
            <Block label="Gmail calls" value={d.tool_log.join('\n')} />
          )}
          {Array.isArray(d.gmail_calls) && d.gmail_calls.length > 0 && (
            <Block label="Gmail calls during this step" value={pretty(d.gmail_calls)} />
          )}
        </>
      )}
      {d.kind === 'llm' && d.call && (
        <>
          <Field
            label="call"
            value={[
              d.call.model,
              `${d.call.prompt_tokens ?? '?'}→${d.call.completion_tokens ?? '?'} tok`,
              d.call.cached_tokens ? `${d.call.cached_tokens} cached` : null,
              usd(d.call.cost_usd),
              d.call.latency != null ? `${Number(d.call.latency).toFixed(2)} s` : null,
              `${d.call.n_messages ?? '?'} msgs · ${d.call.n_tools ?? 0} tools`,
            ]
              .filter(Boolean)
              .join(' · ')}
          />
          {d.call.error && <Block label="error" value={pretty(d.call.error)} />}
          {d.call.reply && <Block label="reply" value={d.call.reply} plain />}
          {d.call.tool_calls && <Block label="tool calls" value={prettyToolCalls(d.call.tool_calls)} />}
          {d.prompt ? (
            <button type="button" className="text-brand-900 underline" onClick={() => setShowPrompt((v) => !v)}>
              {showPrompt ? 'Hide prompt' : 'Show prompt'}
            </button>
          ) : (
            <p className="text-gray-400">prompt not stored for this call</p>
          )}
          {showPrompt && d.prompt && <PromptView prompt={d.prompt} />}
        </>
      )}
      {!['chat', 'agent', 'llm'].includes(d.kind) && <Block label="detail" value={pretty(d)} />}
    </div>
  );
}

const prettyToolCalls = (raw: unknown) => {
  try {
    const calls = typeof raw === 'string' ? JSON.parse(raw) : raw;
    if (!Array.isArray(calls)) return pretty(raw);
    return calls
      .map((c: any) => {
        let args = c?.arguments;
        try {
          args = JSON.stringify(typeof args === 'string' ? JSON.parse(args) : args, null, 2);
        } catch {
          /* keep as logged */
        }
        return `${c?.name}(${args ?? ''})`;
      })
      .join('\n\n');
  } catch {
    return pretty(raw);
  }
};

function Field({ label, value }: { label: string; value: string }) {
  return (
    <div>
      <span className="text-gray-400">{label}: </span>
      <span className="font-mono">{value}</span>
    </div>
  );
}

function Block({ label, value, plain }: { label: string; value: string; plain?: boolean }) {
  return (
    <div>
      <div className="mb-0.5 text-gray-400">{label}</div>
      <pre
        className={clsx(
          'max-h-72 overflow-auto whitespace-pre-wrap break-words rounded-md border border-gray-200 bg-white p-2 text-[11px] leading-4',
          !plain && 'font-mono',
          plain && 'font-sans text-xs',
        )}
      >
        {value || '(empty)'}
      </pre>
    </div>
  );
}

function PromptView({ prompt }: { prompt: Record<string, any> }) {
  const messages: any[] = Array.isArray(prompt.messages) ? prompt.messages : [];
  return (
    <div className="space-y-1 rounded-md border border-gray-200 bg-gray-50 p-2">
      <div className="text-gray-500">
        {messages.length} messages{prompt.tools?.length ? ` · tools: ${prompt.tools.join(', ')}` : ''}
        {prompt.truncated ? ' · truncated at 50 KB' : ''}
      </div>
      {messages.map((m, i) => {
        const content = typeof m.content === 'string' ? m.content : pretty(m.content ?? m.tool_calls ?? m);
        return (
          <details key={i} open={i === messages.length - 1}>
            <summary className="cursor-pointer select-none">
              <span className="font-medium">{m.role}</span>
              <span className="text-gray-400"> · {content.length.toLocaleString()} chars</span>
            </summary>
            <pre className="mt-1 max-h-96 overflow-auto whitespace-pre-wrap break-words rounded border border-gray-200 bg-white p-2 font-mono text-[11px] leading-4">
              {content}
            </pre>
          </details>
        );
      })}
    </div>
  );
}
