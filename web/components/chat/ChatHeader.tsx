interface ChatHeaderProps {
  onOpenSettings: () => void;
  onClearHistory: () => void;
  // The Gmail backend in use; undefined until the server's settings have loaded.
  gmailBackend?: 'composio' | 'mock';
  panelOpen: boolean;
  onTogglePanel: () => void;
}

export function ChatHeader({
  onOpenSettings,
  onClearHistory,
  gmailBackend,
  panelOpen,
  onTogglePanel,
}: ChatHeaderProps) {
  return (
    <header className="mb-3 flex shrink-0 flex-wrap items-center justify-between gap-y-2">
      <div className="flex items-center">
        <h1 className="whitespace-nowrap text-lg font-semibold">OpenPoke 🌴</h1>
      </div>
      <div className="flex items-center gap-2">
        {gmailBackend && (
          <span
            className={`rounded-full px-2.5 py-1 text-xs font-medium ring-1 ring-inset ${
              gmailBackend === 'mock'
                ? 'bg-amber-50 text-amber-700 ring-amber-200'
                : 'bg-emerald-50 text-emerald-700 ring-emerald-200'
            }`}
            title={gmailBackend === 'mock' ? 'Gmail is the mock mailbox' : 'Gmail is your real account via Composio'}
          >
            Gmail: {gmailBackend === 'mock' ? 'Mock' : 'Real'}
          </span>
        )}
        <button
          className={`rounded-md border px-3 py-2 text-sm ${
            panelOpen ? 'border-gray-900 bg-gray-900 text-white hover:bg-gray-800' : 'border-gray-200 hover:bg-gray-50'
          }`}
          onClick={onTogglePanel}
          title="Activity feed, mock mailbox and state"
        >
          QA panel
        </button>
        <button
          className="rounded-md border border-gray-200 px-3 py-2 text-sm hover:bg-gray-50"
          onClick={onOpenSettings}
        >
          Settings
        </button>
        <button
          className="rounded-md border border-gray-200 px-3 py-2 text-sm hover:bg-gray-50"
          onClick={onClearHistory}
        >
          Clear
        </button>
      </div>
    </header>
  );
}
