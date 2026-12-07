// Everything this app keeps in the browser uses one key style: `openpoke:<name>`.
// Keys written before the naming pass are still read when the new one is missing, and removed together with it.

const PREFIX = 'openpoke:';

const LEGACY_KEYS = {
  timezone: 'user_timezone',
  'user-id': 'openpoke_user_id',
  'gmail-connection-request-id': 'gmail_connection_request_id',
  'gmail-connected': 'gmail_connected',
  'gmail-email': 'gmail_email',
} as const;

export type StoredName = keyof typeof LEGACY_KEYS | 'qa-panel';

function legacyKey(name: StoredName): string | undefined {
  return name in LEGACY_KEYS ? LEGACY_KEYS[name as keyof typeof LEGACY_KEYS] : undefined;
}

// Storage can be missing or throw (private windows, blocked site data, server rendering): every call degrades to "nothing stored".
export function readStored(name: StoredName): string | null {
  try {
    const current = window.localStorage.getItem(PREFIX + name);
    if (current !== null) return current;
    const old = legacyKey(name);
    return old ? window.localStorage.getItem(old) : null;
  } catch {
    return null;
  }
}

export function writeStored(name: StoredName, value: string): void {
  try {
    window.localStorage.setItem(PREFIX + name, value);
    const old = legacyKey(name);
    if (old) window.localStorage.removeItem(old);
  } catch {}
}

export function removeStored(name: StoredName): void {
  try {
    window.localStorage.removeItem(PREFIX + name);
    const old = legacyKey(name);
    if (old) window.localStorage.removeItem(old);
  } catch {}
}
