/**
 * Automated design checks over src/design/tokens.css:
 *
 * 1. Text contrast >= 4.5:1 and UI-component contrast >= 3:1 for every pair listed below, in both
 *    themes (WCAG 2.2, criteria 1.4.3 and 1.4.11).
 * 2. The status colours against every surface they appear on, and against their own tints.
 * 3. The categorical plot palette: OKLCH lightness band and chroma floor, and separation of
 *    every pair (not just neighbours, because six joint lines cross each other) under simulated
 *    protanopia and deuteranopia (Machado et al. 2009, severity 1.0) and normal vision.
 *
 * Run by `npm test` (tests/unit/design-contrast.test.ts). For a readable report run:
 *   node tools/design-checks.ts
 */
import { readFileSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { contrastRatio, oklch, parseHex, separation, type Deficiency } from '../src/lib/colour.ts';

export const TOKENS_PATH = path.resolve(
  path.dirname(fileURLToPath(import.meta.url)),
  '..',
  'src',
  'design',
  'tokens.css',
);

export type ThemeName = 'light' | 'dark';
export type Tokens = ReadonlyMap<string, string>;

interface Rule {
  media: string | null;
  selector: string;
  declarations: Map<string, string>;
}

function stripComments(css: string): string {
  return css.replace(/\/\*[\s\S]*?\*\//g, '');
}

function parseDeclarations(body: string): Map<string, string> {
  const out = new Map<string, string>();
  for (const part of body.split(';')) {
    const i = part.indexOf(':');
    if (i < 0) continue;
    const name = part.slice(0, i).trim();
    if (!name.startsWith('--')) continue;
    out.set(
      name,
      part
        .slice(i + 1)
        .trim()
        .replace(/\s+/g, ' '),
    );
  }
  return out;
}

/** A small parser for flat rules and one level of @media nesting, enough for tokens.css. */
export function parseRules(source: string): Rule[] {
  const css = stripComments(source);
  const rules: Rule[] = [];
  let i = 0;
  const parseBlock = (media: string | null, end: number): void => {
    while (i < end) {
      const open = css.indexOf('{', i);
      if (open < 0 || open >= end) {
        i = end;
        return;
      }
      const prelude = css.slice(i, open).trim();
      if (prelude.startsWith('@media')) {
        // find the matching close brace
        let depth = 1;
        let j = open + 1;
        while (j < css.length && depth > 0) {
          if (css[j] === '{') depth++;
          else if (css[j] === '}') depth--;
          j++;
        }
        i = open + 1;
        parseBlock(prelude.slice('@media'.length).trim(), j - 1);
        i = j;
        continue;
      }
      const close = css.indexOf('}', open);
      rules.push({
        media,
        selector: prelude.replace(/\s+/g, ' '),
        declarations: parseDeclarations(css.slice(open + 1, close)),
      });
      i = close + 1;
    }
  };
  parseBlock(null, css.length);
  return rules;
}

export interface ThemeTokens {
  light: Tokens;
  dark: Tokens;
  /** The dark block repeated under prefers-color-scheme: dark. */
  darkFromMedia: Tokens;
}

export function loadThemeTokens(source = readFileSync(TOKENS_PATH, 'utf8')): ThemeTokens {
  const rules = parseRules(source);
  const find = (pred: (r: Rule) => boolean, what: string): Tokens => {
    const found = rules.filter(pred);
    if (found.length !== 1 || found[0] === undefined) {
      throw new Error(`tokens.css: expected exactly one ${what} block, found ${found.length}`);
    }
    return found[0].declarations;
  };
  return {
    light: find(
      (r) => r.media === null && r.selector.includes(`[data-theme='light']`),
      'light theme',
    ),
    dark: find((r) => r.media === null && r.selector === `[data-theme='dark']`, 'dark theme'),
    darkFromMedia: find(
      (r) => r.media?.includes('prefers-color-scheme: dark') === true,
      'OS dark theme',
    ),
  };
}

function colour(tokens: Tokens, name: string): string {
  const v = tokens.get(name);
  if (v === undefined) throw new Error(`token ${name} is not defined`);
  parseHex(v); // throws on anything that is not a plain hex colour
  return v;
}

export interface PairSpec {
  fg: string;
  bg: string;
  min: number;
  kind: 'text' | 'component';
}

const SURFACES = [
  '--color-bg',
  '--color-surface',
  '--color-surface-raised',
  '--color-surface-sunken',
];
const STATUSES = ['good', 'warning', 'serious', 'critical', 'info', 'neutral'];

/** Every foreground/background pair the UI uses, with its required minimum ratio. */
export function contrastPairs(): PairSpec[] {
  const pairs: PairSpec[] = [];
  const text = (fg: string, bg: string): void => {
    pairs.push({ fg, bg, min: 4.5, kind: 'text' });
  };
  const comp = (fg: string, bg: string): void => {
    pairs.push({ fg, bg, min: 3, kind: 'component' });
  };
  for (const bg of SURFACES) {
    for (const fg of [
      '--color-text',
      '--color-text-secondary',
      '--color-text-muted',
      '--color-accent',
    ]) {
      text(fg, bg);
    }
    // Status words and icons appear directly on every surface.
    for (const s of STATUSES) text(`--status-${s}`, bg);
    comp('--color-border-strong', bg);
    comp('--color-focus', bg);
  }
  for (const s of STATUSES) {
    // Pills: the status colour (icon and word) on its own tint, and ordinary text on the tint.
    text(`--status-${s}`, `--status-${s}-bg`);
    text('--color-text', `--status-${s}-bg`);
  }
  text('--color-text-on-accent', '--color-accent');
  text('--color-text-on-accent', '--color-accent-hover');
  text('--color-text', '--color-selected-bg');
  text('--color-stop-text', '--color-stop-bg');
  text('--color-stop-text', '--color-stop-bg-hover');
  // Controls drawn as filled shapes: primary button, toggle on, slider fill, lamp on.
  comp('--color-accent', '--color-surface');
  comp('--color-accent', '--color-surface-raised');
  comp('--color-lamp-on', '--color-surface');
  comp('--color-lamp-on', '--color-surface-sunken');
  comp('--color-meter-fill', '--color-meter-track');
  comp('--color-meter-fill', '--color-surface');
  // The Stop region must stand out from the page around it.
  comp('--color-stop-ring', '--color-bg');
  comp('--color-stop-ring', '--color-surface');
  // Plot lines against the plot surface.
  for (let i = 1; i <= SERIES_COUNT; i++) comp(`--series-${i}`, '--color-surface');
  return pairs;
}

export interface PairResult extends PairSpec {
  theme: ThemeName;
  fgHex: string;
  bgHex: string;
  ratio: number;
  pass: boolean;
}

export function checkContrast(theme: ThemeName, tokens: Tokens): PairResult[] {
  return contrastPairs().map((p) => {
    const fgHex = colour(tokens, p.fg);
    const bgHex = colour(tokens, p.bg);
    const ratio = contrastRatio(fgHex, bgHex);
    return { ...p, theme, fgHex, bgHex, ratio, pass: ratio >= p.min };
  });
}

export const SERIES_COUNT = 6;
/** Thresholds, in ΔE OK × 100 (see src/lib/colour.ts). */
export const CVD_TARGET = 8;
export const NORMAL_VISION_FLOOR = 15;
export const LIGHTNESS_BAND: Record<ThemeName, readonly [number, number]> = {
  light: [0.43, 0.77],
  dark: [0.48, 0.67],
};
export const CHROMA_FLOOR = 0.1;

export interface PaletteFinding {
  theme: ThemeName;
  check: string;
  detail: string;
  value: number;
  limit: number;
  pass: boolean;
}

export function seriesColours(tokens: Tokens): string[] {
  const out: string[] = [];
  for (let i = 1; i <= SERIES_COUNT; i++) out.push(colour(tokens, `--series-${i}`));
  return out;
}

export function checkPalette(theme: ThemeName, tokens: Tokens): PaletteFinding[] {
  const series = seriesColours(tokens);
  const findings: PaletteFinding[] = [];
  const [lo, hi] = LIGHTNESS_BAND[theme];
  series.forEach((hex, i) => {
    const { l, c } = oklch(hex);
    findings.push({
      theme,
      check: 'lightness band',
      detail: `series-${i + 1} ${hex} L=${l.toFixed(3)} (band ${lo}..${hi})`,
      value: l,
      limit: lo,
      pass: l >= lo && l <= hi,
    });
    findings.push({
      theme,
      check: 'chroma floor',
      detail: `series-${i + 1} ${hex} C=${c.toFixed(3)}`,
      value: c,
      limit: CHROMA_FLOOR,
      pass: c >= CHROMA_FLOOR,
    });
  });
  const kinds: Deficiency[] = ['protanopia', 'deuteranopia'];
  for (let a = 0; a < series.length; a++) {
    for (let b = a + 1; b < series.length; b++) {
      const ha = series[a] as string;
      const hb = series[b] as string;
      for (const kind of kinds) {
        const d = separation(ha, hb, kind);
        findings.push({
          theme,
          check: `CVD separation (${kind})`,
          detail: `series-${a + 1} ${ha} vs series-${b + 1} ${hb}: ΔE ${d.toFixed(1)}`,
          value: d,
          limit: CVD_TARGET,
          pass: d >= CVD_TARGET,
        });
      }
      const n = separation(ha, hb, 'normal');
      findings.push({
        theme,
        check: 'normal-vision separation',
        detail: `series-${a + 1} ${ha} vs series-${b + 1} ${hb}: ΔE ${n.toFixed(1)}`,
        value: n,
        limit: NORMAL_VISION_FLOOR,
        pass: n >= NORMAL_VISION_FLOOR,
      });
    }
  }
  // Series colours never reuse a status colour.
  const statusHexes = ['good', 'warning', 'serious', 'critical'].map((s) =>
    colour(tokens, `--status-${s}`).toLowerCase(),
  );
  series.forEach((hex, i) => {
    const reused = statusHexes.includes(hex.toLowerCase());
    findings.push({
      theme,
      check: 'not a status colour',
      detail: `series-${i + 1} ${hex}`,
      value: reused ? 0 : 1,
      limit: 1,
      pass: !reused,
    });
  });
  return findings;
}

function main(): void {
  const themes = loadThemeTokens();
  let failures = 0;
  for (const theme of ['light', 'dark'] as const) {
    const tokens = themes[theme];
    console.log(`\n${theme} theme: contrast`);
    for (const r of checkContrast(theme, tokens)) {
      if (!r.pass) failures++;
      console.log(
        `  ${r.pass ? 'PASS' : 'FAIL'} ${r.ratio.toFixed(2).padStart(5)}:1 (min ${r.min}) ${r.kind.padEnd(9)} ${r.fg} ${r.fgHex} on ${r.bg} ${r.bgHex}`,
      );
    }
    const palette = checkPalette(theme, tokens);
    const worst = (check: string): PaletteFinding | undefined =>
      palette
        .filter((f) => f.check === check)
        .sort((x, y) => x.value - y.value)
        .at(0);
    console.log(`${theme} theme: plot palette`);
    for (const check of [
      'CVD separation (protanopia)',
      'CVD separation (deuteranopia)',
      'normal-vision separation',
    ]) {
      const w = worst(check);
      if (w !== undefined) console.log(`  worst ${check}: ${w.detail}`);
    }
    for (const f of palette) {
      if (!f.pass) {
        failures++;
        console.log(`  FAIL ${f.check}: ${f.detail}`);
      }
    }
  }
  console.log(failures === 0 ? '\nAll design checks pass.' : `\n${failures} check(s) failed.`);
  process.exitCode = failures === 0 ? 0 : 1;
}

if (process.argv[1] !== undefined && fileURLToPath(import.meta.url) === process.argv[1]) main();
