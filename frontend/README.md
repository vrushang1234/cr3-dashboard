# CR3 Dashboard UI

The browser interface for the CR3 dashboard: React 19, Vite 8 and TypeScript (strict). It is
built on the bench PC and served by the server (`PLAN.md`, section 4). This package currently
contains the building blocks and a development gallery; wiring to the server comes in M3.

Requires Node 26 (`.nvmrc`, `engines`). Install with `npm ci`.

## Scripts

| Script                            | What it does                                                                        |
| --------------------------------- | ----------------------------------------------------------------------------------- |
| `npm run dev`                     | Development server on http://localhost:5200. The gallery is at `/gallery.html`.     |
| `npm run build`                   | Typecheck, production build into `dist/`, then `tools/verify-build.ts` checks it.   |
| `npm run typecheck`               | `tsc` for the app (`tsconfig.json`) and for tools and tests (`tsconfig.node.json`). |
| `npm run lint`                    | ESLint (type-aware, strict), fails on any warning.                                  |
| `npm run format` / `format:check` | Prettier: rewrite / check.                                                          |
| `npm test`                        | Unit tests (Vitest, jsdom), including the design checks.                            |
| `npm run e2e`                     | Builds the gallery into `build-gallery/` and runs the Playwright tests against it.  |
| `npm run e2e:gpu`                 | The `@gpu` browser tests on a machine with a real GPU (see below).                  |
| `npm run design-report`           | Prints every contrast and palette check with its measured value.                    |

### Browser tests

`npm run e2e` uses Playwright's Chromium when it is installed (`npx playwright install chromium`,
as on CI), otherwise the local Google Chrome (`channel: 'chrome'`); set `PW_CHANNEL` to choose.
Tests whose title contains `@gpu` (`arm.spec.ts`: 3D rendering; `timing.spec.ts`: heartbeat
rhythm under the 125 Hz demo stream and two WebGL views) need WebGL. The Playwright projects:
`software` runs every other test with the GPU disabled; `gpu-software` runs the `@gpu` tests on
SwiftShader (CPU WebGL) and is left out on a Windows CI runner (no GPU, tens of minutes); it runs
on Linux CI. `PW_SKIP_GPU=1` / `PW_GPU_SOFTWARE=1` drop / force it. On CI the run is bounded: 60 s
per test, 8 minutes in total, stop after 5 failures.

On the Windows PC with its GPU, run the `@gpu` tests on the real GPU with
`npm run e2e:gpu` (from `frontend/`; it builds the gallery, then runs the `gpu-hardware` project
with Chrome's default GPU rendering). Run it after changes to the 3D view or the plots. The preview server runs on 127.0.0.1:5210 and is stopped by
Playwright after the run.

## Structure

```
index.html, src/main.tsx   production entry (App.tsx); the only entry in dist/
gallery.html, src/gallery/ development gallery and its demo data; never in dist/
src/design/                tokens.css (all colours, spacing, type), base.css, theme.ts
src/components/            Button, Toggle, Slider, Select, SegmentedControl (controls.tsx),
                           Panel, StatusPill, Badge, Banner, NumericReadout, Meter, BitGrid
                           (display.tsx), DataTable, LogList, ConfirmDialog, HoldButton, icons
src/hold/                  hold-to-run controller and useHoldToRun hook
src/shell/                 AppShell (top bar, panel grid, Stop region), StopButton, ThemeToggle
src/plot/                  LivePlot (canvas, ring buffers, imperative handle)
src/arm/                   URDF reader, three.js arm graph, ArmViewer3D, robot model URLs
src/lib/                   ring buffer, colour maths, formatting, row virtualisation
tools/                     Vite plugins (robot model, build info), build verifier, design checks
tests/unit/, tests/e2e/    Vitest and Playwright tests
```

## Rules the components keep

- **Stop** lives in the fixed Stop region of `AppShell`: always on screen at 1280×720 and larger,
  above every layer, never inert. Opening a `ConfirmDialog` makes everything else inert. The
  software Stop is a convenience; the physical E-stop is the safety device.
- **Hold-to-run** (`HoldButton`, `useHoldToRun`): a run starts only on a primary pointerdown and
  ends, exactly once, on release, cancel, capture loss, leaving the window, window blur, tab
  hidden, context menu, page hide, disable, unmount, `abort()`, a main-thread stall over 250 ms,
  or a callback error. It never restarts by itself and ignores the keyboard (no shortcuts).
  Opening a dialog calls `abortAllHolds()`.
- **Status** is never colour alone: `StatusPill`, `Banner`, `Meter` and stale readouts always
  show an icon and a word. The four status colours are reserved for status.
- **Live data** goes to `LivePlot` and `ArmViewer3D` through their imperative handles, never
  through React state, so a 125 Hz stream does not re-render the page.
- **Colours** come only from `tokens.css`. `npm test` checks text contrast (4.5:1), component
  contrast (3:1) and status colours in both themes, and that the six plot colours stay apart
  under simulated protanopia and deuteranopia (every pair, ΔE OK ≥ 8).

## How the robot model reaches the build

The URDF and STL meshes stay in `third_party/dobot/ros-6axis/` and are never copied into git or
edited. `tools/robot-model-plugin.ts` copies them into `dist/assets/cr3-model/` with content
hashes in their names (in development it serves them from place), and provides the module
`virtual:cr3-robot-model` with their URLs. The URDF's `package://dobot_description/<path>` URIs
map to `third_party/dobot/ros-6axis/<path>` (`src/arm/robotAssets.ts`). The kinematic chain is
read from the URDF at load time. `tools/verify-build.ts` checks that every built copy is
byte-identical to its source.

The build also writes `dist/build-info.json` (build id, time, git commit, file list and a content
hash); the same build id is compiled into the UI for the version handshake in M3.

## Adding a panel

1. Create `src/panels/<Name>Panel.tsx` that returns a `Panel` with a `className` giving its grid
   span (`span-3` … `span-12`, on a 12-column grid).
2. Build it from the components above. Values that change faster than a few times a second go
   through a handle (`LivePlot`, `ArmViewer3D`) or a small component with its own state, not
   through state at the page level.
3. Any motion control is a `HoldButton`; any confirmation is a `ConfirmDialog`. Never queue or
   retry a motion command in the UI.
4. Use tokens from `tokens.css` for every colour. If you add a colour pair, add it to
   `contrastPairs()` in `tools/design-checks.ts`.
5. Place the panel in `App.tsx` inside `AppShell`, add an entry to the gallery if it introduces
   a new component, and add tests.
