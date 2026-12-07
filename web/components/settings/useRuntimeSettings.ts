'use client';
import { useCallback, useEffect, useState } from 'react';
import { FALLBACK_MIN_POLL_SECONDS, type RuntimeSettings, type RuntimeSettingsUpdate } from './types';

function toRuntimeSettings(payload: any): RuntimeSettings | null {
  if (!payload || (payload.gmail_backend !== 'composio' && payload.gmail_backend !== 'mock')) return null;
  const poll = Number(payload.watcher_poll_seconds);
  const min = Number(payload.min_watcher_poll_seconds);
  return {
    gmail_backend: payload.gmail_backend,
    watcher_poll_seconds: Number.isFinite(poll) ? poll : 60,
    min_watcher_poll_seconds: Number.isFinite(min) && min > 0 ? min : FALLBACK_MIN_POLL_SECONDS,
  };
}

export function useRuntimeSettings() {
  const [runtime, setRuntime] = useState<RuntimeSettings | null>(null);

  const refresh = useCallback(async (): Promise<RuntimeSettings | null> => {
    try {
      const res = await fetch('/api/settings', { cache: 'no-store' });
      if (!res.ok) return null;
      const next = toRuntimeSettings(await res.json());
      if (next) setRuntime(next);
      return next;
    } catch {
      return null;
    }
  }, []);

  // Resolves to an error message, or '' when the server accepted the change.
  const save = useCallback(async (update: RuntimeSettingsUpdate): Promise<string> => {
    try {
      const res = await fetch('/api/settings', {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(update),
      });
      const data = await res.json().catch(() => ({}));
      const next = res.ok ? toRuntimeSettings(data) : null;
      if (!next) {
        const detail = Array.isArray(data?.detail) ? data.detail[0]?.msg : '';
        return data?.error && data.error !== 'Invalid request'
          ? String(data.error)
          : detail || `Failed (${res.status})`;
      }
      setRuntime(next);
      return '';
    } catch (e: any) {
      return e?.message || 'Failed to save settings';
    }
  }, []);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  return { runtime, refresh, save } as const;
}
