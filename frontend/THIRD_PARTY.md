# Third-party software in the UI

Everything that ships in the built UI (`dist/`). Exact versions are pinned by
`package-lock.json`. Only permissive licences (MIT, BSD, Apache-2.0, ISC) are allowed for runtime
dependencies.

## Runtime npm packages

| Package     | Version | Licence | Why                                                                               |
| ----------- | ------- | ------- | --------------------------------------------------------------------------------- |
| `react`     | 19.3.1  | MIT     | UI components                                                                     |
| `react-dom` | 19.3.1  | MIT     | Rendering React in the browser                                                    |
| `scheduler` | 0.28.0  | MIT     | Dependency of `react-dom`                                                         |
| `three`     | 0.187.0 | MIT     | 3D arm view (WebGL renderer, `STLLoader` and `OrbitControls` from `three/addons`) |

Check with `npm ls --omit=dev --all`. Add a row here whenever a runtime dependency is added.

## Data files copied into the build

| Files                                | Source                                                                                | Licence                       |
| ------------------------------------ | ------------------------------------------------------------------------------------- | ----------------------------- |
| `cr3_robot.urdf`, `meshes/cr3/*.STL` | `third_party/dobot/ros-6axis/` (Dobot TCP-IP-ROS-6AXis, see `third_party/SOURCES.md`) | MIT, Copyright (c) 2023 Dobot |

They are copied byte for byte by `tools/robot-model-plugin.ts`; `tools/verify-build.ts` checks
that each built copy is identical to its source.

## Development-only packages

Not shipped. Build, lint, format and test tools: `vite`, `@vitejs/plugin-react`, `typescript`,
`eslint`, `@eslint/js`, `typescript-eslint`, `eslint-plugin-react-hooks`, `globals`, `prettier`,
`vitest`, `jsdom`, `@testing-library/react`, `@testing-library/dom`, `@playwright/test` and type
packages (`@types/*`). Their versions are in `package.json` and pinned with their dependencies
by `package-lock.json`.
