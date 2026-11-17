import { useState, type ReactElement } from 'react';
import { AppShell } from './shell/AppShell.tsx';
import { StopButton } from './shell/StopButton.tsx';
import { ThemeToggle } from './shell/ThemeToggle.tsx';
import { Banner, Panel, StatusPill } from './components/display.tsx';

/**
 * The production page. Until the server contract exists (M3) it is the empty frame: it shows
 * that it has no connection, and the Stop button says so instead of pretending to stop anything.
 */
export function App(): ReactElement {
  const [stopPressedAt, setStopPressedAt] = useState<string | null>(null);
  return (
    <AppShell
      title="CR3 Dashboard"
      status={
        <StatusPill status="neutral" label="Not connected" detail="no server in this build" />
      }
      controls={<ThemeToggle />}
      stop={
        <StopButton
          onStop={() => {
            setStopPressedAt(new Date().toLocaleTimeString());
          }}
        />
      }
      banners={
        <>
          {stopPressedAt !== null && (
            <Banner
              kind="critical"
              title={`Stop pressed at ${stopPressedAt}, but nothing is connected.`}
            >
              This page has no server connection, so the software Stop cannot reach a robot. Use the
              physical E-stop.
            </Banner>
          )}
          <Banner kind="info" title="Interface build without a server connection.">
            The dashboard panels arrive with the server (milestone M3). Build {__BUILD_ID__}.
          </Banner>
        </>
      }
    >
      <Panel title="Status" className="span-12">
        <p>No robot data: this build does not connect to a server.</p>
      </Panel>
    </AppShell>
  );
}
