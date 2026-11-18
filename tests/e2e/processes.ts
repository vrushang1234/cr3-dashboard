import { type ChildProcess, spawn, spawnSync, type SpawnOptions } from 'node:child_process';
import { rmSync } from 'node:fs';
import { slow } from './slow.ts';

/**
 * Every child process the browser tests start goes through here, so that on every platform the
 * whole tree it started is gone, and confirmed gone, before its folders are removed.
 *
 * On Windows a virtual environment's `python.exe` is a launcher that starts the real
 * interpreter as a child: ending only the launcher (`child.kill()`) leaves the real process
 * running with its files open and its ports bound. `taskkill /T /F` on the launcher's pid, while
 * the launcher is still alive, reaches the whole tree. On POSIX the child is its own process
 * group leader (`detached`), and the group is killed.
 */

const WINDOWS = process.platform === 'win32';
const live = new Set<ChildProcess>();

process.on('exit', () => {
  for (const child of live) killTreeNow(child);
});

export function spawnTree(command: string, args: string[], options: SpawnOptions): ChildProcess {
  const child = spawn(command, args, { ...options, detached: !WINDOWS, windowsHide: true });
  live.add(child);
  return child;
}

function killTreeNow(child: ChildProcess): void {
  const pid = child.pid;
  if (pid === undefined) return;
  if (WINDOWS) {
    spawnSync('taskkill', ['/PID', String(pid), '/T', '/F'], { windowsHide: true, stdio: 'ignore' });
  } else {
    try {
      process.kill(-pid, 'SIGKILL');
    } catch {
      // the group is already gone
    }
  }
}

function exitedAlready(child: ChildProcess): boolean {
  return child.exitCode !== null || child.signalCode !== null;
}

/**
 * Stops the process and everything it started, and returns only when the root has exited and
 * the tree has been force-ended. `graceful` first asks a POSIX child to stop with SIGINT (the
 * server's documented Ctrl+C) and waits up to `gracefulMs` for it; Windows has no way to send
 * Ctrl+C to a child from Node, so there the tree is ended at once.
 */
export async function stopTree(
  child: ChildProcess,
  graceful = false,
  gracefulMs = slow(10_000),
): Promise<void> {
  if (!exitedAlready(child)) {
    const exited = new Promise<void>((r) => child.once('exit', () => r()));
    if (graceful && !WINDOWS) {
      child.kill('SIGINT');
      const timer = setTimeout(() => {
        killTreeNow(child);
      }, gracefulMs);
      await exited;
      clearTimeout(timer);
    } else {
      killTreeNow(child);
      await exited;
    }
  }
  // Sweep whatever the root left behind (POSIX group members). On Windows nothing can be found
  // once the root is gone, which is why the tree is ended before the root exits.
  killTreeNow(child);
  live.delete(child);
}

/** rmSync that retries: Windows keeps a file busy for a moment after its process has gone. */
export function removeFolder(path: string): void {
  rmSync(path, { recursive: true, force: true, maxRetries: 20, retryDelay: 250 });
}
