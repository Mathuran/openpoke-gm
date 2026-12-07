'use client';
import { useCallback, useEffect, useState } from 'react';
import { readStored, writeStored } from '@/components/storage';
import type { Settings } from './types';

export function useSettings() {
  const [settings, setSettings] = useState<Settings>({ timezone: '' });
  // False until the stored settings have been read (they are read after the first render).
  const [loaded, setLoaded] = useState(false);

  useEffect(() => {
    setSettings({ timezone: readStored('timezone') ?? '' });
    setLoaded(true);
  }, []);

  const persist = useCallback((s: Settings) => {
    setSettings(s);
    writeStored('timezone', s.timezone);
  }, []);

  return { settings, loaded, setSettings: persist } as const;
}
