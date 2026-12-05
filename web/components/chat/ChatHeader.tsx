interface ChatHeaderProps {
  onOpenSettings: () => void;
  onClearHistory: () => void;
  // The Gmail backend in use; undefined until the server's settings have loaded.
  gmailBackend?: 'composio' | 'mock';
}

export function ChatHeader({ onOpenSettings, onClearHistory, gmailBackend }: ChatHeaderProps) {
  return (
    <header className="mb-4 flex items-center justify-between">
      <div className="flex items-center">
        <h1 className="text-lg font-semibold">OpenPoke 🌴</h1>
      </div>
      <div className="flex items-center gap-2">
        {gmailBackend && (
          <span
            className={`rounded-full px-2.5 py-1 text-xs font-medium ring-1 ring-inset ${
              gmailBackend === 'mock'
                ? 'bg-amber-50 text-amber-700 ring-amber-200'
                : 'bg-emerald-50 text-emerald-700 ring-emerald-200'
            }`}
            title={gmailBackend === 'mock' ? 'Gmail is the local mock inbox' : 'Gmail is your real account via Composio'}
          >
            Gmail: {gmailBackend === 'mock' ? 'Mock' : 'Real'}
          </span>
        )}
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
