'use client';

import { useEffect, useState } from 'react';
import { type QaState, type StatePart, getJson, shortDate } from './api';

const POLL_INTERVAL_MS = 3000;

// L2: what OpenPoke remembers right now. Rarely needed, so it sits behind a button.

export function StateDrawer({ onClose }: { onClose: () => void }) {
  const [state, setState] = useState<QaState | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let live = true;
    const load = () =>
      getJson<QaState>('state')
        .then((s) => live && (setState(s), setError(null)))
        .catch((err) => live && setError(err?.message || 'Failed to load state'));
    void load();
    const id = window.setInterval(() => void load(), POLL_INTERVAL_MS);
    return () => {
      live = false;
      window.clearInterval(id);
    };
  }, []);

  return (
    <div className="absolute inset-y-0 right-0 z-20 flex w-full max-w-md flex-col border-l border-gray-200 bg-white shadow-xl">
      <div className="flex items-center justify-between border-b border-gray-100 px-3 py-2">
        <h2 className="text-sm font-semibold">State</h2>
        <button
          type="button"
          className="rounded-md px-2 py-0.5 text-sm text-gray-500 hover:bg-gray-100"
          onClick={onClose}
        >
          Close
        </button>
      </div>
      {error && <div className="bg-red-50 px-3 py-1.5 text-xs text-red-700">{error}</div>}
      {state && (
        <div className="flex-1 space-y-4 overflow-y-auto p-3 text-xs">
          <Section title="Agents" part={state.agents} count={(a) => a.length}>
            {(agents) =>
              agents.length === 0 ? (
                <Empty>No execution agents yet.</Empty>
              ) : (
                <ul className="space-y-2">
                  {agents.map((a) => (
                    <li key={a.name} className="rounded-md border border-gray-200 p-2">
                      <div className="flex items-baseline gap-2">
                        <span className="font-medium">{a.name}</span>
                        {a.status !== 'active' && <span className="chip">{a.status}</span>}
                        <span className="ml-auto text-gray-400">
                          used {a.use_count}× · {shortDate(a.last_used_at)}
                        </span>
                      </div>
                      {a.summary && <p className="mt-1 text-gray-600">{a.summary}</p>}
                      {a.aliases.length > 0 && <p className="mt-1 text-gray-400">aka {a.aliases.join(', ')}</p>}
                    </li>
                  ))}
                </ul>
              )
            }
          </Section>
          <Section title="Triggers" part={state.triggers} count={(t) => t.length}>
            {(triggers) =>
              triggers.length === 0 ? (
                <Empty>No reminders or schedules.</Empty>
              ) : (
                <ul className="space-y-2">
                  {triggers.map((t) => (
                    <li key={t.id} className="rounded-md border border-gray-200 p-2">
                      <div className="flex items-baseline gap-2">
                        <span className="font-medium">{t.agent_name}</span>
                        <span className="chip">{t.status}</span>
                        <span className="ml-auto text-gray-400">
                          {t.next_fire_at ? `next ${new Date(t.next_fire_at).toLocaleString()}` : 'not scheduled'}
                        </span>
                      </div>
                      <p className="mt-1 text-gray-600">{t.payload}</p>
                      {t.recurrence_rule && <p className="mt-1 font-mono text-gray-400">{t.recurrence_rule}</p>}
                      {t.last_error && <p className="mt-1 text-red-600">{t.last_error}</p>}
                    </li>
                  ))}
                </ul>
              )
            }
          </Section>
          <Section title="Core memory" part={state.memory}>
            {(memory) => (
              <pre className="whitespace-pre-wrap break-words rounded-md border border-gray-200 bg-gray-50 p-2 font-sans text-xs leading-5">
                {memory.text}
              </pre>
            )}
          </Section>
        </div>
      )}
    </div>
  );
}

function Section<T>({
  title,
  part,
  count,
  children,
}: {
  title: string;
  part: StatePart<T>;
  count?: (data: T) => number;
  children: (data: T) => React.ReactNode;
}) {
  return (
    <section>
      <h3 className="mb-1.5 font-semibold uppercase tracking-wide text-gray-500">
        {title}
        {part.ok && part.data !== undefined && count ? ` · ${count(part.data)}` : ''}
      </h3>
      {part.ok && part.data !== undefined ? (
        children(part.data)
      ) : (
        <p className="text-red-600">{part.error || 'unavailable'}</p>
      )}
    </section>
  );
}

function Empty({ children }: { children: React.ReactNode }) {
  return <p className="text-gray-400">{children}</p>;
}
