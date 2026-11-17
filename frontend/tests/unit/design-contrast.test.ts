/**
 * Runs the design checks in tools/design-checks.ts over src/design/tokens.css: text and
 * component contrast in both themes, status colours, and the plot palette's separation under
 * simulated colour-vision deficiency.
 */
import { describe, expect, it } from 'vitest';
import {
  checkContrast,
  checkPalette,
  contrastPairs,
  loadThemeTokens,
  parseRules,
} from '../../tools/design-checks.ts';
import { contrastRatio, separation, simulateHex } from '../../src/lib/colour.ts';

const themes = loadThemeTokens();

describe('colour maths', () => {
  it('matches known WCAG contrast values', () => {
    expect(contrastRatio('#ffffff', '#000000')).toBeCloseTo(21, 6);
    expect(contrastRatio('#777777', '#ffffff')).toBeCloseTo(4.48, 2);
    expect(contrastRatio('#0000ff', '#ffffff')).toBeCloseTo(8.59, 2);
  });

  it('simulates dichromacy plausibly: red and green collapse, blue and yellow do not', () => {
    expect(separation('#d62728', '#2ca02c', 'deuteranopia')).toBeLessThan(
      separation('#d62728', '#2ca02c', 'normal') / 2,
    );
    expect(separation('#1f77b4', '#ffdd00', 'protanopia')).toBeGreaterThan(30);
    expect(simulateHex('#808080', 'protanopia')).toBe('#808080'); // greys are unchanged
  });
});

describe('tokens.css', () => {
  it('defines the dark theme identically for the OS preference and the explicit choice', () => {
    expect(Object.fromEntries(themes.darkFromMedia)).toEqual(Object.fromEntries(themes.dark));
  });

  it('defines the same colour tokens in both themes', () => {
    const colourNames = (m: ReadonlyMap<string, string>): string[] =>
      [...m.keys()]
        .filter(
          (k) =>
            k.startsWith('--color') ||
            k.startsWith('--status') ||
            k.startsWith('--series') ||
            k.startsWith('--viewer'),
        )
        .sort();
    expect(colourNames(themes.dark)).toEqual(colourNames(themes.light));
  });

  it('parses nested @media blocks', () => {
    const rules = parseRules(':root{--a:#fff}@media (x){.b{--c:#000}}');
    expect(rules.map((r) => [r.media, r.selector])).toEqual([
      [null, ':root'],
      ['(x)', '.b'],
    ]);
  });
});

describe.each(['light', 'dark'] as const)('%s theme', (theme) => {
  const tokens = themes[theme];

  it('checks a meaningful number of pairs', () => {
    expect(contrastPairs().length).toBeGreaterThan(60);
  });

  it('text pairs reach 4.5:1', () => {
    const failing = checkContrast(theme, tokens)
      .filter((r) => r.kind === 'text' && !r.pass)
      .map((r) => `${r.fg} on ${r.bg}: ${r.ratio.toFixed(2)}`);
    expect(failing).toEqual([]);
  });

  it('component pairs reach 3:1', () => {
    const failing = checkContrast(theme, tokens)
      .filter((r) => r.kind === 'component' && !r.pass)
      .map((r) => `${r.fg} on ${r.bg}: ${r.ratio.toFixed(2)}`);
    expect(failing).toEqual([]);
  });

  it('status colours reach 4.5:1 on every surface and on their own tint', () => {
    const status = checkContrast(theme, tokens).filter((r) => r.fg.startsWith('--status-'));
    expect(status.length).toBeGreaterThanOrEqual(4 * 4 + 4);
    expect(status.filter((r) => r.ratio < 4.5).map((r) => `${r.fg} on ${r.bg}`)).toEqual([]);
  });

  it('plot palette passes the colour-vision-deficiency separation check (all pairs)', () => {
    const findings = checkPalette(theme, tokens);
    expect(findings.filter((f) => f.check.startsWith('CVD')).length).toBe(15 * 2);
    expect(findings.filter((f) => !f.pass).map((f) => `${f.check}: ${f.detail}`)).toEqual([]);
  });
});
