'use client';

import { useEffect, useRef, useState } from 'react';
import { type ActivityPage, type ActivityRow, HttpError, type TurnRollup, byTime, getJson, qs } from './api';

const POLL_INTERVAL_MS = 1000;
const KEEP_ROWS = 3000;

export function useActivity(background: boolean, resetKey: number) {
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
      if (document.hidden) {
        // Nobody is looking: wait without asking the server (the next visible tick catches up from the cursor).
        timer = window.setTimeout(() => void poll(), POLL_INTERVAL_MS);
        return;
      }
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
      } catch (err: unknown) {
        if (stopped) return;
        // A cleared history invalidates the cursor: start over from the latest rows.
        if (err instanceof HttpError && err.status === 400) cursor.current = null;
        setError(err instanceof Error && err.message ? err.message : 'Failed to load activity');
      }
      if (!stopped) timer = window.setTimeout(() => void poll(), again ? 0 : POLL_INTERVAL_MS);
    };

    void poll();
    return () => {
      stopped = true;
      window.clearTimeout(timer);
    };
  }, [background, resetKey]);

  return { rows, turns, hidden, error };
}
