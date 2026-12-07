'use client';
import { useCallback, useEffect, useState } from 'react';
import { readStored, writeStored } from '@/components/storage';
import type { Settings } from './types';

export function useSettings() {
  const [settings, setSettings] = useState<Settings>({ timezone: '' });

  useEffect(() => {
    setSettings({ timezone: readStored('timezone') || '' });
  }, []);

  const persist = useCallback((s: Settings) => {
    setSettings(s);
    writeStored('timezone', s.timezone);
  }, []);

  return { settings, setSettings: persist } as const;
}
