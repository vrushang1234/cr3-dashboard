import type { ReactElement } from 'react';
import { SegmentedControl } from '../components/controls.tsx';
import { setThemePreference, useThemePreference, type ThemePreference } from '../design/theme.ts';

const OPTIONS = [
  { value: 'system', label: 'Auto' },
  { value: 'light', label: 'Light' },
  { value: 'dark', label: 'Dark' },
] as const satisfies readonly { value: ThemePreference; label: string }[];

/** Theme choice: follow the OS (default), or pin light or dark. The choice persists. */
export function ThemeToggle(): ReactElement {
  const pref = useThemePreference();
  return (
    <SegmentedControl
      label="Theme"
      hideLabel
      size="sm"
      value={pref}
      options={OPTIONS}
      onChange={setThemePreference}
    />
  );
}
