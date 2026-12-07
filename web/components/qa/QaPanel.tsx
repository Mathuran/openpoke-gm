'use client';

import clsx from 'clsx';
import { useCallback, useState } from 'react';
import { ActivityFeed } from './ActivityFeed';
import { InboxView } from './InboxView';
import { StateDrawer } from './StateDrawer';

// The right-hand pane: Activity (default) and Inbox tabs, plus the State drawer.

type Tab = 'activity' | 'inbox';

interface QaPanelProps {
  resetKey: number;
  gmailBackend?: 'composio' | 'mock';
  onUseMock: () => void;
}

export function QaPanel({ resetKey, gmailBackend, onUseMock }: QaPanelProps) {
  const [tab, setTab] = useState<Tab>('activity');
  const [stateOpen, setStateOpen] = useState(false);
  const [openThread, setOpenThread] = useState<{ id: string; nonce: number } | null>(null);

  const showThread = useCallback((id: string) => {
    setOpenThread({ id, nonce: Date.now() });
    setTab('inbox');
  }, []);

  return (
    <div className="card relative flex h-full min-h-0 flex-col overflow-hidden">
      <div className="flex items-center gap-1 border-b border-gray-200 px-2 py-1.5">
        {(['activity', 'inbox'] as Tab[]).map((t) => (
          <button
            key={t}
            type="button"
            onClick={() => setTab(t)}
            className={clsx(
              'rounded-md px-3 py-1 text-sm capitalize',
              tab === t ? 'bg-gray-900 text-white' : 'text-gray-600 hover:bg-gray-100',
            )}
          >
            {t}
          </button>
        ))}
        <button
          type="button"
          onClick={() => setStateOpen((v) => !v)}
          className={clsx(
            'ml-auto rounded-md px-3 py-1 text-sm',
            stateOpen ? 'bg-gray-900 text-white' : 'text-gray-600 hover:bg-gray-100',
          )}
          title="Core memory, agent directory and triggers"
        >
          State ▸
        </button>
      </div>
      <div className="min-h-0 flex-1">
        {/* Both stay mounted so the feed keeps its cursor and the inbox its place. */}
        <div className={clsx('h-full', tab !== 'activity' && 'hidden')}>
          <ActivityFeed resetKey={resetKey} onOpenThread={showThread} />
        </div>
        <div className={clsx('h-full', tab !== 'inbox' && 'hidden')}>
          <InboxView openThread={openThread} gmailBackend={gmailBackend} onUseMock={onUseMock} />
        </div>
      </div>
      {stateOpen && <StateDrawer onClose={() => setStateOpen(false)} />}
    </div>
  );
}
