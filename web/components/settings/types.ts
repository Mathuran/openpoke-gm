export interface Settings {
  timezone: string;
}

export type GmailBackend = 'composio' | 'mock';

// Server-side settings (GET/PUT /api/settings): live backend and watcher rate, unlike the browser-local Settings above.
export interface RuntimeSettings {
  gmail_backend: GmailBackend;
  watcher_poll_seconds: number;
  min_watcher_poll_seconds: number;
}

export type RuntimeSettingsUpdate = Partial<Pick<RuntimeSettings, 'gmail_backend' | 'watcher_poll_seconds'>>;

export const FALLBACK_MIN_POLL_SECONDS = 5;
