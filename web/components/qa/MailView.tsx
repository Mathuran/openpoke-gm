'use client';

import clsx from 'clsx';
import { type FormEvent, useCallback, useEffect, useState } from 'react';
import {
  type Folder,
  type MailMessage,
  type MailThread,
  type Mailbox,
  type ThreadSummary,
  getJson,
  personLabel,
  postJson,
  qs,
  shortDate,
} from './api';

// The mock Gmail mailbox, as the user sees it. One composer covers both sides: leave From as the
// user to act as the user, or pick (or type) an outside sender to play the other side.

const POLL_INTERVAL_MS = 3000;
const MAIN_FOLDERS = ['INBOX', 'STARRED', 'IMPORTANT', 'SENT', 'DRAFT', 'ALL', 'SPAM', 'TRASH'];

interface MailViewProps {
  openThread: { id: string; nonce: number } | null;
  gmailBackend?: 'composio' | 'mock';
  onUseMock: () => void;
}

export function MailView({ openThread, gmailBackend, onUseMock }: MailViewProps) {
  const [mailboxes, setMailboxes] = useState<Mailbox[]>([]);
  const [folders, setFolders] = useState<Folder[]>([]);
  const [folder, setFolder] = useState('INBOX');
  const [query, setQuery] = useState('');
  const [threads, setThreads] = useState<ThreadSummary[]>([]);
  const [threadId, setThreadId] = useState<string | null>(null);
  const [composing, setComposing] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [tick, setTick] = useState(0);
  const refresh = useCallback(() => setTick((t) => t + 1), []);

  useEffect(() => {
    if (openThread) {
      setThreadId(openThread.id);
      setComposing(false);
    }
  }, [openThread]);

  useEffect(() => {
    const id = window.setInterval(refresh, POLL_INTERVAL_MS);
    return () => window.clearInterval(id);
  }, [refresh]);

  useEffect(() => {
    if (gmailBackend !== 'mock') return;
    let live = true;
    Promise.all([
      getJson<{ mailboxes: Mailbox[] }>('mock-gmail/mailboxes'),
      getJson<{ folders: Folder[] }>('mock-gmail/folders'),
      getJson<{ threads: ThreadSummary[] }>(`mock-gmail/threads${qs({ folder, q: query.trim(), page_size: 100 })}`),
    ])
      .then(([m, f, t]) => {
        if (!live) return;
        setMailboxes(m.mailboxes);
        setFolders(f.folders);
        setThreads(t.threads);
        setError(null);
      })
      .catch((err) => live && setError(err?.message || 'Failed to load the mock mailbox'));
    return () => {
      live = false;
    };
  }, [folder, query, tick, gmailBackend]);

  if (gmailBackend === 'composio') {
    return (
      <div className="flex h-full flex-col items-center justify-center gap-3 p-6 text-center text-sm text-gray-600">
        <p>The Mail view needs Gmail: Mock. Activity still works with real Gmail.</p>
        <button type="button" className="btn" onClick={onUseMock}>
          Switch to Gmail: Mock
        </button>
      </div>
    );
  }

  const user = mailboxes.find((m) => m.is_user);
  const shownFolders = MAIN_FOLDERS.map((id) => folders.find((f) => f.id === id)).filter(Boolean) as Folder[];

  return (
    <div className="flex h-full flex-col">
      <div className="flex items-center gap-2 border-b border-gray-100 px-3 py-1.5">
        <div className="flex flex-1 gap-1 overflow-x-auto">
          {shownFolders.map((f) => (
            <button
              key={f.id}
              type="button"
              onClick={() => {
                setFolder(f.id);
                setThreadId(null);
                setComposing(false);
              }}
              className={clsx(
                'shrink-0 rounded-full px-2.5 py-0.5 text-xs',
                folder === f.id && !threadId && !composing
                  ? 'bg-brand-600 text-white'
                  : 'text-gray-600 hover:bg-gray-100',
              )}
            >
              {f.name}
              {f.unread > 0 && <span className="ml-1 font-semibold">{f.unread}</span>}
            </button>
          ))}
        </div>
        <button
          type="button"
          className="shrink-0 rounded-md border border-gray-200 px-2.5 py-1 text-xs hover:bg-gray-50"
          onClick={() => {
            setComposing(true);
            setThreadId(null);
          }}
        >
          Compose
        </button>
      </div>
      {error && <div className="bg-red-50 px-3 py-1.5 text-xs text-red-700">{error}</div>}

      <div className="flex-1 overflow-y-auto">
        {composing ? (
          <Composer
            mailboxes={mailboxes}
            onCancel={() => setComposing(false)}
            onSent={() => {
              setComposing(false);
              refresh();
            }}
          />
        ) : threadId ? (
          <ThreadView
            id={threadId}
            tick={tick}
            mailboxes={mailboxes}
            onBack={() => setThreadId(null)}
            onChanged={refresh}
          />
        ) : (
          <>
            <div className="px-3 py-2">
              <input
                className="w-full rounded-md border border-gray-200 px-2.5 py-1 text-xs focus:border-brand-500 focus:outline-none"
                placeholder={`Search ${folders.find((f) => f.id === folder)?.name ?? folder} (Gmail syntax, e.g. from:alice is:unread)`}
                value={query}
                onChange={(e) => setQuery(e.target.value)}
              />
            </div>
            {threads.length === 0 && <p className="p-6 text-center text-sm text-gray-500">No threads here.</p>}
            {threads.map((t) => (
              <ThreadRow key={t.id} thread={t} userEmail={user?.email} onOpen={() => setThreadId(t.id)} />
            ))}
          </>
        )}
      </div>
    </div>
  );
}

function ThreadRow({ thread, userEmail, onOpen }: { thread: ThreadSummary; userEmail?: string; onOpen: () => void }) {
  const others = thread.participants.filter((p) => p.email !== userEmail);
  const who = (others.length ? others : thread.participants).map(personLabel).join(', ');
  return (
    <button
      type="button"
      onClick={onOpen}
      className={clsx(
        'flex w-full flex-col gap-0.5 border-b border-gray-50 px-3 py-2 text-left hover:bg-gray-50',
        thread.unread && 'bg-brand-50/30',
      )}
    >
      <div className="flex items-baseline gap-2 text-sm">
        <span className={clsx('min-w-0 flex-1 truncate', thread.unread ? 'font-semibold' : 'text-gray-700')}>
          {thread.starred && <span className="mr-1 text-amber-500">★</span>}
          {who}
          {thread.message_count > 1 && <span className="ml-1 text-xs text-gray-400">{thread.message_count}</span>}
        </span>
        <span className="shrink-0 text-xs text-gray-400">{shortDate(thread.last_date)}</span>
      </div>
      <div className="truncate text-xs">
        <span className={thread.unread ? 'font-semibold' : 'text-gray-700'}>{thread.subject || '(no subject)'}</span>
        <span className="text-gray-400"> · {thread.snippet}</span>
      </div>
    </button>
  );
}

interface ThreadViewProps {
  id: string;
  tick: number;
  mailboxes: Mailbox[];
  onBack: () => void;
  onChanged: () => void;
}

function ThreadView({ id, tick, mailboxes, onBack, onChanged }: ThreadViewProps) {
  const [thread, setThread] = useState<MailThread | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [replyTo, setReplyTo] = useState<string | null>(null);

  useEffect(() => {
    let live = true;
    getJson<MailThread>(`mock-gmail/threads/${encodeURIComponent(id)}`)
      .then((t) => {
        if (!live) return;
        setThread(t);
        setError(null);
      })
      .catch((err) => live && setError(err?.message || 'Failed to load the thread'));
    return () => {
      live = false;
    };
  }, [id, tick]);

  const last = thread?.messages[thread.messages.length - 1];
  const mark = useCallback(
    async (changes: Record<string, boolean>) => {
      if (!last) return;
      try {
        await postJson(`mock-gmail/messages/${encodeURIComponent(last.id)}/mark`, { ...changes, whole_thread: true });
        onChanged();
      } catch (err: any) {
        setError(err?.message || 'Failed to update');
      }
    },
    [last, onChanged],
  );

  const unread = thread?.messages.some((m) => m.unread);
  const starred = thread?.messages.some((m) => m.starred);
  const hasInboxLabel = thread?.messages.some((m) => m.label_names.includes('INBOX'));

  return (
    <div className="p-3">
      <div className="mb-2 flex flex-wrap items-center gap-1.5 text-xs">
        <button
          type="button"
          className="rounded-md border border-gray-200 px-2 py-0.5 hover:bg-gray-50"
          onClick={onBack}
        >
          ← Back
        </button>
        {thread && (
          <>
            <button
              type="button"
              className="rounded-md border border-gray-200 px-2 py-0.5 hover:bg-gray-50"
              onClick={() => mark({ read: !!unread })}
            >
              Mark {unread ? 'read' : 'unread'}
            </button>
            <button
              type="button"
              className="rounded-md border border-gray-200 px-2 py-0.5 hover:bg-gray-50"
              onClick={() => mark({ starred: !starred })}
            >
              {starred ? 'Unstar' : 'Star'}
            </button>
            {hasInboxLabel && (
              <button
                type="button"
                className="rounded-md border border-gray-200 px-2 py-0.5 hover:bg-gray-50"
                onClick={() => mark({ archived: true })}
              >
                Archive
              </button>
            )}
          </>
        )}
        <span className="ml-auto font-mono text-gray-400">{id}</span>
      </div>
      {error && <div className="mb-2 rounded bg-red-50 px-2 py-1 text-xs text-red-700">{error}</div>}
      {thread && (
        <>
          <h2 className="mb-2 text-sm font-semibold">{thread.subject || '(no subject)'}</h2>
          <div className="space-y-2">
            {thread.messages.map((m) => (
              <MessageCard
                key={m.id}
                message={m}
                replying={replyTo === m.id}
                onReply={() => setReplyTo((cur) => (cur === m.id ? null : m.id))}
              >
                {replyTo === m.id && (
                  <ReplyForm
                    message={m}
                    mailboxes={mailboxes}
                    onDone={() => {
                      setReplyTo(null);
                      onChanged();
                    }}
                  />
                )}
              </MessageCard>
            ))}
          </div>
        </>
      )}
    </div>
  );
}

const HIDDEN_LABELS = new Set(['UNREAD', 'STARRED', 'CATEGORY_PERSONAL']);

function MessageCard({
  message,
  replying,
  onReply,
  children,
}: {
  message: MailMessage;
  replying: boolean;
  onReply: () => void;
  children: React.ReactNode;
}) {
  const labels = message.label_names.filter((l) => !HIDDEN_LABELS.has(l));
  return (
    <div
      className={clsx(
        'rounded-lg border p-2.5 text-xs',
        message.unread ? 'border-brand-200 bg-brand-50/30' : 'border-gray-200',
      )}
    >
      <div className="flex items-baseline gap-2">
        <span className="font-semibold text-gray-800">{personLabel(message.from)}</span>
        <span className="truncate text-gray-400">&lt;{message.from.email}&gt;</span>
        <span className="ml-auto shrink-0 text-gray-400">{shortDate(message.date)}</span>
      </div>
      <div className="text-gray-500">
        to {message.to.map((p) => p.email).join(', ')}
        {message.cc.length > 0 && `, cc ${message.cc.map((p) => p.email).join(', ')}`}
        {labels.length > 0 && <span className="ml-2 text-gray-400">{labels.join(' · ')}</span>}
      </div>
      <pre className="mt-2 whitespace-pre-wrap break-words font-sans text-[13px] leading-5 text-gray-800">
        {message.text}
      </pre>
      <div className="mt-2">
        <button type="button" className="text-brand-900 underline" onClick={onReply}>
          {replying ? 'Cancel reply' : 'Reply'}
        </button>
        <span className="ml-3 font-mono text-gray-300">{message.id}</span>
      </div>
      {children}
    </div>
  );
}

function FromField({
  value,
  onChange,
  mailboxes,
}: {
  value: string;
  onChange: (v: string) => void;
  mailboxes: Mailbox[];
}) {
  return (
    <label className="flex items-center gap-2">
      <span className="w-12 shrink-0 text-gray-500">From</span>
      <input
        list="qa-mailboxes"
        className="flex-1 rounded-md border border-gray-200 px-2 py-1 focus:border-brand-500 focus:outline-none"
        value={value}
        onChange={(e) => onChange(e.target.value)}
        placeholder="Name <someone@example.test>"
      />
      <datalist id="qa-mailboxes">
        {mailboxes.map((m) => (
          <option key={m.email} value={m.from}>
            {m.is_user ? 'you (the user)' : 'outside sender'}
          </option>
        ))}
      </datalist>
    </label>
  );
}

function ReplyForm({ message, mailboxes, onDone }: { message: MailMessage; mailboxes: Mailbox[]; onDone: () => void }) {
  const user = mailboxes.find((m) => m.is_user);
  // Reply to mail someone else sent as the user; reply to the user's own mail as the other side.
  const fromUser = message.from.email !== user?.email;
  const other = mailboxes.find((m) => !m.is_user && message.to.some((p) => p.email === m.email));
  const [frm, setFrm] = useState(fromUser ? (user?.from ?? '') : (other?.from ?? ''));
  const [body, setBody] = useState('');
  const [replyAll, setReplyAll] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    try {
      await postJson(`mock-gmail/messages/${encodeURIComponent(message.id)}/reply`, {
        from: frm || undefined,
        body,
        reply_all: replyAll,
      });
      onDone();
    } catch (err: any) {
      setError(err?.message || 'Failed to send');
    } finally {
      setBusy(false);
    }
  };

  return (
    <form onSubmit={submit} className="mt-2 space-y-1.5 border-t border-gray-100 pt-2">
      <FromField value={frm} onChange={setFrm} mailboxes={mailboxes} />
      <textarea
        className="h-24 w-full rounded-md border border-gray-200 p-2 text-[13px] focus:border-brand-500 focus:outline-none"
        value={body}
        onChange={(e) => setBody(e.target.value)}
        placeholder="Reply…"
        autoFocus
      />
      {error && <div className="text-red-600">{error}</div>}
      <div className="flex items-center gap-3">
        <button type="submit" className="btn py-1" disabled={busy || !body.trim()}>
          Send reply
        </button>
        <label className="flex items-center gap-1 text-gray-500">
          <input type="checkbox" checked={replyAll} onChange={(e) => setReplyAll(e.target.checked)} /> reply all
        </label>
      </div>
    </form>
  );
}

function Composer({ mailboxes, onCancel, onSent }: { mailboxes: Mailbox[]; onCancel: () => void; onSent: () => void }) {
  const user = mailboxes.find((m) => m.is_user);
  const correspondent = mailboxes.find((m) => !m.is_user);
  // The usual QA move is mail arriving from outside, so start as an outside sender.
  const [frm, setFrm] = useState(correspondent?.from ?? 'Alice Chen <alice@acme.test>');
  const [to, setTo] = useState('');
  const [subject, setSubject] = useState('');
  const [body, setBody] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const asUser = !!user && frm.includes(user.email);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    try {
      await postJson('mock-gmail/compose', { from: frm, to: to.trim() || undefined, subject, body });
      onSent();
    } catch (err: any) {
      setError(err?.message || 'Failed to send');
    } finally {
      setBusy(false);
    }
  };

  return (
    <form onSubmit={submit} className="space-y-1.5 p-3 text-xs">
      <FromField value={frm} onChange={setFrm} mailboxes={mailboxes} />
      <label className="flex items-center gap-2">
        <span className="w-12 shrink-0 text-gray-500">To</span>
        <input
          className="flex-1 rounded-md border border-gray-200 px-2 py-1 focus:border-brand-500 focus:outline-none"
          value={to}
          onChange={(e) => setTo(e.target.value)}
          placeholder={asUser ? 'someone@example.test' : `${user?.email ?? 'the user'} (default)`}
        />
      </label>
      <label className="flex items-center gap-2">
        <span className="w-12 shrink-0 text-gray-500">Subject</span>
        <input
          className="flex-1 rounded-md border border-gray-200 px-2 py-1 focus:border-brand-500 focus:outline-none"
          value={subject}
          onChange={(e) => setSubject(e.target.value)}
        />
      </label>
      <textarea
        className="h-40 w-full rounded-md border border-gray-200 p-2 text-[13px] focus:border-brand-500 focus:outline-none"
        value={body}
        onChange={(e) => setBody(e.target.value)}
        placeholder="Message"
      />
      {error && <div className="text-red-600">{error}</div>}
      <div className="flex items-center gap-2">
        <button type="submit" className="btn py-1" disabled={busy || !frm.trim() || (asUser && !to.trim())}>
          Send
        </button>
        <button
          type="button"
          className="rounded-md border border-gray-200 px-3 py-1 hover:bg-gray-50"
          onClick={onCancel}
        >
          Cancel
        </button>
        <span className="text-gray-400">
          {asUser ? 'Sending as the user' : 'Arrives in the user’s INBOX from an outside sender'}
        </span>
      </div>
    </form>
  );
}
