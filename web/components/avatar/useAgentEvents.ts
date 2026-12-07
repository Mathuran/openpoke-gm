'use client';

import { useEffect, useRef, useState } from 'react';
import { IDLE_VIEW, nextWakeMs, onEvent, onTick } from '../../lib/avatar/reducer';
import type { AvatarView } from '../../lib/avatar/reducer';
import type { AgentEvent, AvatarState } from '../../lib/avatar/types';

// Follows the server's stream of background-work events (/api/avatar/events) and says which pose the
// avatar should show and in what words. If the stream is not there (server down, old browser) it stays
// idle without complaint: the avatar is a nicety, never an error banner.

const STREAM_URL = '/api/avatar/events';
const RETRY_MS = [1000, 2000, 5000, 15000, 30000];

export function useAgentEvents(): { state: AvatarState; caption: string; connected: boolean } {
  const [view, setView] = useState<AvatarView>(IDLE_VIEW);
  const [connected, setConnected] = useState(false);
  const lastId = useRef(0);

  // The stream.
  useEffect(() => {
    if (typeof EventSource === 'undefined') return;
    let source: EventSource | null = null;
    let retry: number | undefined;
    let attempt = 0;
    let stopped = false;

    const open = () => {
      // A browser reconnects by itself and sends Last-Event-ID. After a hard failure we reopen ourselves,
      // so say where we got to.
      const after = lastId.current ? `?after=${lastId.current}` : '';
      source = new EventSource(`${STREAM_URL}${after}`);
      source.onopen = () => {
        attempt = 0;
        setConnected(true);
      };
      source.onmessage = (message) => {
        try {
          const event = JSON.parse(String(message.data)) as AgentEvent;
          const id = Number(event.id);
          if (Number.isFinite(id)) {
            if (id <= lastId.current) return; // already shown
            lastId.current = id;
          }
          setView((current) => onEvent(current, event, Date.now()));
        } catch (error) {
          console.debug('Ignoring a malformed avatar event', error);
        }
      };
      source.onerror = () => {
        setConnected(false);
        if (source?.readyState === EventSource.CLOSED && !stopped) {
          source.close(); // the server answered with an error: the browser will not retry, we do
          retry = window.setTimeout(open, RETRY_MS[Math.min(attempt++, RETRY_MS.length - 1)]);
        }
      };
    };

    open();
    return () => {
      stopped = true;
      window.clearTimeout(retry);
      source?.close();
    };
  }, []);

  // The clock: success back to idle, quiet runs back to idle, a pose that waited out its minimum time.
  useEffect(() => {
    const wait = nextWakeMs(view, Date.now());
    if (wait === null) return;
    const timer = window.setTimeout(() => setView((current) => onTick(current, Date.now())), wait);
    return () => window.clearTimeout(timer);
  }, [view]);

  return { state: view.state, caption: view.caption, connected };
}
