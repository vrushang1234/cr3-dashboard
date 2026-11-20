import {
  useEffect,
  useImperativeHandle,
  useRef,
  useState,
  type ReactElement,
  type Ref,
} from 'react';
import {
  AmbientLight,
  AxesHelper,
  BoxGeometry,
  BufferGeometry,
  Color,
  DirectionalLight,
  GridHelper,
  Group,
  HemisphereLight,
  Material,
  Mesh,
  MeshStandardMaterial,
  PerspectiveCamera,
  Scene,
  Vector3,
  WebGLRenderer,
} from 'three';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';
import { STLLoader } from 'three/addons/loaders/STLLoader.js';
import { cssVar, watchThemeChanges } from '../design/theme.ts';
import { Button } from '../components/controls.tsx';
import { Banner } from '../components/display.tsx';
import { parseUrdf, serialChain } from './urdf.ts';
import {
  buildArmGraph,
  flangePositionMm,
  rpyToQuaternion,
  setJointAngles,
  type ArmGraph,
} from './armGraph.ts';
import { CR3_URDF_URL, resolveMeshUrl } from './robotAssets.ts';
import './ArmViewer3D.css';

export type ArmViewerStatus = 'loading' | 'ready' | 'no-webgl' | 'error';

export interface ArmViewer3DHandle {
  /** Sets the six joint angles in degrees. Cheap: schedules at most one render per frame. */
  setJointsDeg: (jointsDeg: readonly number[]) => void;
  /** The flange position in the robot base frame, mm, from the drawn model; null until loaded. */
  getFlangePositionMm: () => [number, number, number] | null;
  resetView: () => void;
  status: () => ArmViewerStatus;
  /** Frames rendered since mount (rendering is on demand, so this stays still when idle). */
  renderCount: () => number;
}

export interface ArmViewer3DProps {
  /** Names the view for assistive technology. */
  label?: string;
  heightPx?: number;
  initialJointsDeg?: readonly number[];
  urdfUrl?: string;
  onStatus?: (status: ArmViewerStatus) => void;
  ref?: Ref<ArmViewer3DHandle>;
}

/** The block standing in for the gripper: width, depth, length along the flange normal (m). */
const GRIPPER_SIZE_M: readonly [number, number, number] = [0.07, 0.05, 0.12];
const HOME_TARGET = new Vector3(0.0, 0.4, 0.0);
const HOME_CAMERA = new Vector3(1.45, 1.05, 1.45);

interface Viewer {
  renderer: WebGLRenderer;
  scene: Scene;
  camera: PerspectiveCamera;
  controls: OrbitControls;
  graph: ArmGraph | null;
  robotMaterial: MeshStandardMaterial;
  gripperMaterial: MeshStandardMaterial;
  grid: GridHelper;
  raf: number;
  renders: number;
  pendingJoints: readonly number[] | null;
}

function webglAvailable(): boolean {
  try {
    const c = document.createElement('canvas');
    const gl = c.getContext('webgl2') ?? c.getContext('webgl');
    if (gl === null) return false;
    gl.getExtension('WEBGL_lose_context')?.loseContext(); // release the probe context at once
    return true;
  } catch {
    return false;
  }
}

/**
 * The CR3 drawn from Dobot's URDF and meshes. Display only: nothing is commanded from it.
 *
 * Rendering is on demand: a frame is drawn when joints change, the camera moves, the size or
 * the theme changes, never in a permanent loop. All GPU resources are released on unmount.
 */
export function ArmViewer3D({
  label = 'Robot arm, 3D view',
  heightPx = 320,
  initialJointsDeg = [0, 0, 0, 0, 0, 0],
  urdfUrl = CR3_URDF_URL,
  onStatus,
  ref,
}: ArmViewer3DProps): ReactElement {
  const hostRef = useRef<HTMLDivElement>(null);
  const viewerRef = useRef<Viewer | null>(null);
  const statusRef = useRef<ArmViewerStatus>('loading');
  const [status, setStatus] = useState<ArmViewerStatus>('loading');
  const [errorText, setErrorText] = useState('');
  const onStatusRef = useRef(onStatus);
  const initialRef = useRef(initialJointsDeg);

  useEffect(() => {
    onStatusRef.current = onStatus;
  });

  useImperativeHandle(
    ref,
    (): ArmViewer3DHandle => ({
      setJointsDeg(jointsDeg) {
        const v = viewerRef.current;
        if (v === null) return;
        if (v.graph === null) {
          v.pendingJoints = [...jointsDeg];
          return;
        }
        setJointAngles(v.graph, jointsDeg);
        requestRender(v);
      },
      getFlangePositionMm() {
        const g = viewerRef.current?.graph;
        return g === null || g === undefined ? null : flangePositionMm(g);
      },
      resetView() {
        const v = viewerRef.current;
        if (v !== null) resetCamera(v);
      },
      status: () => statusRef.current,
      renderCount: () => viewerRef.current?.renders ?? 0,
    }),
    [],
  );

  useEffect(() => {
    const host = hostRef.current;
    if (host === null) return undefined;
    const report = (s: ArmViewerStatus, text = ''): void => {
      statusRef.current = s;
      setStatus(s);
      setErrorText(text);
      onStatusRef.current?.(s);
    };

    if (!webglAvailable()) {
      report('no-webgl');
      return undefined;
    }
    let renderer: WebGLRenderer;
    try {
      renderer = new WebGLRenderer({ antialias: true, powerPreference: 'low-power' });
    } catch {
      report('no-webgl');
      return undefined;
    }
    renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
    renderer.domElement.className = 'arm-viewer__canvas';
    renderer.domElement.setAttribute('aria-hidden', 'true');
    host.append(renderer.domElement);

    const scene = new Scene();
    const camera = new PerspectiveCamera(35, 1, 0.01, 20);
    const controls = new OrbitControls(camera, renderer.domElement);
    controls.enableDamping = false; // damping would need a continuous loop
    controls.screenSpacePanning = true;
    controls.minDistance = 0.2;
    controls.maxDistance = 5;

    scene.add(new HemisphereLight(0xffffff, 0x444444, 1.6));
    scene.add(new AmbientLight(0xffffff, 0.35));
    const key = new DirectionalLight(0xffffff, 2.2);
    key.position.set(2, 3, 1.5);
    scene.add(key);
    const fill = new DirectionalLight(0xffffff, 0.8);
    fill.position.set(-2, 1.5, -1);
    scene.add(fill);

    // URDF is Z-up; three.js is Y-up. Everything robot-related hangs under this group.
    const world = new Group();
    world.rotation.x = -Math.PI / 2;
    scene.add(world);
    const grid = new GridHelper(2, 20);
    scene.add(grid);
    const axes = new AxesHelper(0.25); // base frame: X red, Y green, Z blue
    world.add(axes);

    const robotMaterial = new MeshStandardMaterial({ metalness: 0.15, roughness: 0.55 });
    const gripperMaterial = new MeshStandardMaterial({ metalness: 0.05, roughness: 0.7 });

    const v: Viewer = {
      renderer,
      scene,
      camera,
      controls,
      graph: null,
      robotMaterial,
      gripperMaterial,
      grid,
      raf: 0,
      renders: 0,
      pendingJoints: null,
    };
    viewerRef.current = v;
    applyTheme(v, host);
    resetCamera(v);
    controls.addEventListener('change', () => {
      requestRender(v);
    });

    const resize = (): void => {
      const r = host.getBoundingClientRect();
      if (r.width < 1 || r.height < 1) return;
      renderer.setSize(r.width, r.height, false);
      camera.aspect = r.width / r.height;
      camera.updateProjectionMatrix();
      renderNow(v); // immediately, so a resize never shows a stretched frame
    };
    const ro = new ResizeObserver(resize);
    ro.observe(host);
    resize();

    const offTheme = watchThemeChanges(() => {
      applyTheme(v, host);
      requestRender(v);
    });

    const abort = new AbortController();
    void (async () => {
      try {
        const res = await fetch(urdfUrl, { signal: abort.signal });
        if (!res.ok) throw new Error(`URDF: HTTP ${String(res.status)}`);
        const robot = parseUrdf(await res.text());
        const chain = serialChain(robot, 6);
        const graph = buildArmGraph(chain);
        const loader = new STLLoader();
        const meshes = await Promise.all(
          [...robot.links.values()].flatMap((link) =>
            link.visuals.map(async (visual) => {
              const r = await fetch(resolveMeshUrl(visual.meshFilename), { signal: abort.signal });
              if (!r.ok) throw new Error(`${visual.meshFilename}: HTTP ${String(r.status)}`);
              const geometry = loader.parse(await r.arrayBuffer());
              geometry.computeVertexNormals();
              return { link: link.name, visual, geometry };
            }),
          ),
        );
        if (abort.signal.aborted) {
          for (const m of meshes) m.geometry.dispose();
          return;
        }
        for (const m of meshes) {
          const mesh = new Mesh(m.geometry, robotMaterial);
          mesh.position.set(...m.visual.originXyz);
          mesh.quaternion.copy(rpyToQuaternion(m.visual.originRpy));
          mesh.scale.set(...m.visual.meshScale);
          graph.links.get(m.link)?.add(mesh);
        }
        const gripper = new Mesh(new BoxGeometry(...GRIPPER_SIZE_M), gripperMaterial);
        gripper.position.set(0, 0, GRIPPER_SIZE_M[2] / 2); // out along the flange normal (+Z)
        gripper.name = 'gripper-block';
        graph.tip.add(gripper);
        world.add(graph.root);
        v.graph = graph;
        setJointAngles(graph, v.pendingJoints ?? initialRef.current);
        v.pendingJoints = null;
        renderNow(v);
        report('ready');
      } catch (e) {
        if (abort.signal.aborted) return;
        report('error', e instanceof Error ? e.message : String(e));
      }
    })();

    return () => {
      abort.abort();
      offTheme();
      ro.disconnect();
      if (v.raf !== 0) cancelAnimationFrame(v.raf);
      v.raf = 0;
      controls.dispose();
      const geometries = new Set<BufferGeometry>();
      const materials = new Set<Material>([robotMaterial, gripperMaterial]);
      scene.traverse((o) => {
        const m = o as Partial<Mesh> & {
          geometry?: BufferGeometry;
          material?: Material | Material[];
        };
        if (m.geometry !== undefined) geometries.add(m.geometry);
        if (Array.isArray(m.material)) for (const x of m.material) materials.add(x);
        else if (m.material !== undefined) materials.add(m.material);
      });
      for (const g of geometries) g.dispose();
      for (const m of materials) m.dispose();
      renderer.dispose();
      renderer.forceContextLoss();
      renderer.domElement.remove();
      viewerRef.current = null;
    };
  }, [urdfUrl]);

  return (
    <figure className="arm-viewer" aria-label={label}>
      <div
        ref={hostRef}
        className="arm-viewer__host"
        style={{ height: `${String(heightPx)}px` }}
        data-status={status}
        role="img"
        aria-label={`${label}. Drag to orbit, right-drag to pan, wheel to zoom.`}
      >
        {status === 'loading' && <p className="arm-viewer__note">Loading robot model…</p>}
        {status === 'no-webgl' && (
          <div className="arm-viewer__message">
            <Banner kind="warning" title="3D view unavailable">
              This browser could not start WebGL, so the arm cannot be drawn. Joint values are still
              shown as numbers. Enabling hardware acceleration in the browser settings usually fixes
              this.
            </Banner>
          </div>
        )}
        {status === 'error' && (
          <div className="arm-viewer__message">
            <Banner kind="warning" title="Robot model failed to load">
              {errorText}
            </Banner>
          </div>
        )}
      </div>
      <div className="arm-viewer__bar">
        <span className="arm-viewer__hint">Drag: orbit · Right-drag: pan · Wheel: zoom</span>
        <Button
          size="sm"
          variant="ghost"
          data-press-free=""
          disabled={status !== 'ready'}
          onClick={() => {
            const v = viewerRef.current;
            if (v !== null) resetCamera(v);
          }}
        >
          Reset view
        </Button>
      </div>
    </figure>
  );
}

function renderNow(v: Viewer): void {
  if (v.raf !== 0) {
    cancelAnimationFrame(v.raf);
    v.raf = 0;
  }
  v.renderer.render(v.scene, v.camera);
  v.renders++;
}

function requestRender(v: Viewer): void {
  if (v.raf !== 0) return;
  v.raf = requestAnimationFrame(() => {
    v.raf = 0;
    v.renderer.render(v.scene, v.camera);
    v.renders++;
  });
}

function resetCamera(v: Viewer): void {
  v.camera.position.copy(HOME_CAMERA);
  v.controls.target.copy(HOME_TARGET);
  v.controls.update(); // fires "change", which schedules a render
  requestRender(v);
}

function applyTheme(v: Viewer, host: Element): void {
  v.scene.background = new Color(cssVar(host, '--viewer-bg'));
  v.robotMaterial.color.set(cssVar(host, '--viewer-robot'));
  v.gripperMaterial.color.set(cssVar(host, '--viewer-gripper'));
  const gridColour = new Color(cssVar(host, '--viewer-grid'));
  // GridHelper uses vertex colours; recolour them so the grid follows the theme.
  const colours = v.grid.geometry.getAttribute('color');
  for (let i = 0; i < colours.count; i++) {
    colours.setXYZ(i, gridColour.r, gridColour.g, gridColour.b);
  }
  colours.needsUpdate = true;
}
