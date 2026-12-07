'use client';

import { useCallback, useEffect, useRef, useState } from 'react';
import { Avatar } from '@/components/avatar/Avatar';
import { useAgentEvents } from '@/components/avatar/useAgentEvents';
import { SettingsModal } from '@/components/settings/SettingsModal';
import { useRuntimeSettings } from '@/components/settings/useRuntimeSettings';
import { useSettings } from '@/components/settings/useSettings';
import { readStored, writeStored } from '@/components/storage';
import { ChatHeader } from '@/components/chat/ChatHeader';
import { ChatInput } from '@/components/chat/ChatInput';
import { ChatMessages } from '@/components/chat/ChatMessages';
import { ErrorBanner } from '@/components/chat/ErrorBanner';
import { useAutoScroll } from '@/components/chat/useAutoScroll';
import type { ChatBubble } from '@/components/chat/types';
import { QaErrorBoundary } from '@/components/qa/QaErrorBoundary';
import { QaPanel } from '@/components/qa/QaPanel';

const POLL_INTERVAL_MS = 1500; // chat history
const RESPONSE_POLL_INTERVAL_MS = 1000; // while waiting for the assistant's reply
const TYPING_PING_MS = 1000;
const TIMEZONE_RETRY_MS = 5000;
const TIMEZONE_RETRIES = 5;

const formatEscapeCharacters = (text: string): string => {
  return text.replace(/\\n/g, '\n').replace(/\\t/g, '\t').replace(/\\r/g, '\r').replace(/\\\\/g, '\\');
};

interface HistoryMessage {
  role: string;
  content: string;
}

const isRenderableMessage = (entry: unknown): entry is HistoryMessage => {
  if (typeof entry !== 'object' || entry === null) return false;
  const { role, content } = entry as Record<string, unknown>;
  return typeof role === 'string' && typeof content === 'string' && content.trim().length > 0;
};

const toBubbles = (payload: unknown): ChatBubble[] => {
  const messages = (payload as { messages?: unknown } | null)?.messages;
  if (!Array.isArray(messages)) return [];

  return messages.filter(isRenderableMessage).map((message, index) => ({
    id: `history-${index}`,
    role: message.role,
    text: formatEscapeCharacters(message.content),
  }));
};

export default function Page() {
  const { settings, loaded: settingsLoaded, setSettings } = useSettings();
  const { runtime, refresh: refreshRuntime, save: saveRuntime } = useRuntimeSettings();
  const avatar = useAgentEvents();
  const [open, setOpen] = useState(false);
  const [input, setInput] = useState('');
  const [messages, setMessages] = useState<ChatBubble[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [isWaitingForResponse, setIsWaitingForResponse] = useState(false);
  const [panelOpen, setPanelOpen] = useState(true);
  const [feedResetKey, setFeedResetKey] = useState(0);

  useEffect(() => {
    if (readStored('qa-panel') === 'closed') setPanelOpen(false);
  }, []);

  const togglePanel = useCallback(() => {
    setPanelOpen((open) => {
      writeStored('qa-panel', open ? 'closed' : 'open');
      return !open;
    });
  }, []);

  const switchToMockGmail = useCallback(() => {
    void saveRuntime({ gmail_backend: 'mock' });
  }, [saveRuntime]);
  const { scrollContainerRef, handleScroll } = useAutoScroll({
    items: messages,
    isWaiting: isWaitingForResponse,
  });
  const openSettings = useCallback(() => setOpen(true), [setOpen]);
  const closeSettings = useCallback(() => setOpen(false), [setOpen]);

  const loadHistory = useCallback(async () => {
    try {
      const res = await fetch('/api/chat/history', { cache: 'no-store' });
      if (!res.ok) return;
      const data: unknown = await res.json();
      setMessages(toBubbles(data));
    } catch (err: unknown) {
      if (err instanceof Error && err.name === 'AbortError') return;
      console.error('Failed to load chat history', err);
    }
  }, []);

  useEffect(() => {
    void loadHistory();
  }, [loadHistory]);

  // Tell the server the user's timezone: the one chosen in Settings, else the browser's (which is then stored).
  // Waits for the stored value to be read, or a saved choice would be overwritten by the browser's zone on every load.
  const postedTimezone = useRef<string | null>(null);
  useEffect(() => {
    if (!settingsLoaded) return;
    const timezone = settings.timezone || Intl.DateTimeFormat().resolvedOptions().timeZone;
    if (!timezone || postedTimezone.current === timezone) return;

    let cancelled = false;
    let timer: number | undefined;
    const post = async (attempt: number) => {
      try {
        const response = await fetch('/api/timezone', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ timezone }),
        });
        if (response.ok) {
          postedTimezone.current = timezone;
          if (!cancelled && !settings.timezone) setSettings({ timezone });
          return;
        }
      } catch (error) {
        console.debug('Timezone update failed:', error);
      }
      // The server may still be starting: try again a few times, so reminders are not read in UTC until a reload.
      if (!cancelled && attempt < TIMEZONE_RETRIES) {
        timer = window.setTimeout(() => void post(attempt + 1), TIMEZONE_RETRY_MS);
      }
    };

    void post(1);
    return () => {
      cancelled = true;
      window.clearTimeout(timer);
    };
  }, [settingsLoaded, settings.timezone, setSettings]);

  useEffect(() => {
    const intervalId = window.setInterval(() => {
      if (document.hidden) return; // nobody is looking: do not poll the whole transcript every 1.5 s
      void loadHistory();
    }, POLL_INTERVAL_MS);

    return () => window.clearInterval(intervalId);
  }, [loadHistory]);

  const canSubmit = input.trim().length > 0;
  const inputPlaceholder = 'Type a message…';

  const sendMessage = useCallback(
    async (text: string) => {
      const trimmed = text.trim();
      if (!trimmed) return;

      setError(null);
      setIsWaitingForResponse(true);

      // Optimistically add the user message immediately
      const userMessage: ChatBubble = {
        id: `user-${Date.now()}`,
        role: 'user',
        text: formatEscapeCharacters(trimmed),
      };
      setMessages((prev) => {
        const newMessages = [...prev, userMessage];
        return newMessages;
      });

      try {
        const res = await fetch('/api/chat', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            messages: [{ role: 'user', content: trimmed }],
          }),
        });

        if (!(res.ok || res.status === 202)) {
          const detail = await res.text();
          throw new Error(detail || `Request failed (${res.status})`);
        }
      } catch (err: unknown) {
        console.error('Failed to send message', err);
        setError(err instanceof Error && err.message ? err.message : 'Failed to send message');
        // Remove the optimistic message on error
        setMessages((prev) => prev.filter((msg) => msg.id !== userMessage.id));
        setIsWaitingForResponse(false);
        throw err instanceof Error ? err : new Error('Failed to send message');
      } finally {
        // Poll until we get the assistant's response
        let pollAttempts = 0;
        const maxPollAttempts = 30; // Max 30 attempts (30 seconds)

        const pollForAssistantResponse = async () => {
          pollAttempts++;

          try {
            const res = await fetch('/api/chat/history', { cache: 'no-store' });
            if (res.ok) {
              const data: unknown = await res.json();
              const currentMessages = toBubbles(data);

              // Check if the last message is from assistant and contains our user message
              const lastMessage = currentMessages[currentMessages.length - 1];
              const hasUserMessage = currentMessages.some((msg) => msg.text === trimmed && msg.role === 'user');
              const hasAssistantResponse = lastMessage?.role === 'assistant' && hasUserMessage;

              if (hasAssistantResponse) {
                // We got the assistant response, update messages and stop loading
                setMessages(currentMessages);
                setIsWaitingForResponse(false);
                return;
              }
            }
          } catch (err) {
            console.error('Error polling for response:', err);
          }

          // Continue polling if we haven't exceeded max attempts
          if (pollAttempts < maxPollAttempts) {
            setTimeout(() => void pollForAssistantResponse(), RESPONSE_POLL_INTERVAL_MS);
          } else {
            // Timeout - stop loading and update messages anyway
            setIsWaitingForResponse(false);
            await loadHistory();
          }
        };

        // Start polling after a brief delay
        setTimeout(() => void pollForAssistantResponse(), RESPONSE_POLL_INTERVAL_MS);
      }
    },
    [loadHistory],
  );

  const handleClearHistory = useCallback(async () => {
    try {
      const res = await fetch('/api/chat/history', { method: 'DELETE' });
      if (!res.ok) {
        console.error('Failed to clear chat history', res.statusText);
        return;
      }
      setMessages([]);
      setFeedResetKey((k) => k + 1);
    } catch (err) {
      console.error('Failed to clear chat history', err);
    }
  }, [setMessages]);

  const triggerClearHistory = useCallback(() => {
    // Clear also removes the agents, their logs and every scheduled reminder, which the chat does not show.
    const ok = window.confirm(
      'Clear the conversation?\n\nThis also deletes the activity feed, all agents and every scheduled reminder. It cannot be undone.',
    );
    if (ok) void handleClearHistory();
  }, [handleClearHistory]);

  const lastTypingPing = useRef(0);

  const handleSubmit = useCallback(async () => {
    if (!canSubmit) return;
    const value = input;
    setInput('');
    lastTypingPing.current = 0;
    try {
      await sendMessage(value);
    } catch {
      setInput(value);
    }
  }, [canSubmit, input, sendMessage, setInput]);

  const handleInputChange = useCallback(
    (value: string) => {
      setInput(value);
      const now = Date.now();
      if (value.trim() && now - lastTypingPing.current >= TYPING_PING_MS) {
        lastTypingPing.current = now;
        void fetch('/api/chat/typing', { method: 'POST' }).catch(() => {
          /* the typing ping is best-effort */
        });
      }
    },
    [setInput],
  );

  const clearError = useCallback(() => setError(null), [setError]);

  return (
    <main className="chat-bg flex h-screen flex-col p-4 sm:p-6">
      {/* The header spans the page either way, so its buttons stay put when the panel toggles. */}
      <div className="flex min-h-0 flex-1 flex-col">
        <ChatHeader
          onOpenSettings={openSettings}
          onClearHistory={triggerClearHistory}
          gmailBackend={runtime?.gmail_backend}
          panelOpen={panelOpen}
          onTogglePanel={togglePanel}
        />

        <div className="flex min-h-0 flex-1 flex-col gap-4 sm:flex-row">
          <div
            className={`card flex min-h-0 flex-col overflow-hidden ${
              panelOpen ? 'flex-1 sm:w-[40%] sm:min-w-[340px] sm:max-w-2xl sm:flex-none' : 'mx-auto w-full max-w-2xl'
            }`}
          >
            <Avatar
              variant="banner"
              state={avatar.state}
              caption={avatar.caption}
              className="shrink-0 border-b border-gray-200 bg-gradient-to-b from-sky-50 to-white px-4 py-2"
            />

            <ChatMessages
              messages={messages}
              isWaitingForResponse={isWaitingForResponse}
              scrollContainerRef={scrollContainerRef}
              onScroll={handleScroll}
            />

            <div className="border-t border-gray-200 p-3">
              {error && <ErrorBanner message={error} onDismiss={clearError} />}

              <ChatInput
                value={input}
                canSubmit={canSubmit}
                placeholder={inputPlaceholder}
                onChange={handleInputChange}
                onSubmit={handleSubmit}
              />
            </div>
          </div>

          {panelOpen && (
            <div className="min-h-0 min-w-0 flex-1">
              <QaErrorBoundary resetKey={feedResetKey}>
                <QaPanel resetKey={feedResetKey} gmailBackend={runtime?.gmail_backend} onUseMock={switchToMockGmail} />
              </QaErrorBoundary>
            </div>
          )}
        </div>

        <SettingsModal
          open={open}
          onClose={closeSettings}
          settings={settings}
          onSave={setSettings}
          runtime={runtime}
          onRuntimeRefresh={refreshRuntime}
          onRuntimeSave={saveRuntime}
        />
      </div>
    </main>
  );
}
