interface ChatHeaderProps {
  onOpenSettings: () => void;
  onClearHistory: () => void;
  agentMode?: 'new' | 'legacy' | null;
}

export function ChatHeader({ onOpenSettings, onClearHistory, agentMode }: ChatHeaderProps) {
  return (
    <header className="mb-4 flex items-center justify-between">
      <div className="flex items-center">
        <h1 className="text-lg font-semibold">OpenPoke 🌴</h1>
        {agentMode && (
          <button
            type="button"
            onClick={onOpenSettings}
            title="Agent setup (change in Settings)"
            className={`ml-3 rounded-full px-2.5 py-0.5 text-xs font-medium ring-1 ring-inset ${
              agentMode === 'legacy'
                ? 'bg-amber-50 text-amber-700 ring-amber-200'
                : 'bg-emerald-50 text-emerald-700 ring-emerald-200'
            }`}
          >
            {agentMode === 'legacy' ? 'Original agents' : 'New agents'}
          </button>
        )}
      </div>
      <div className="flex items-center gap-2">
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
