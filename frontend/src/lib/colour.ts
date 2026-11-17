/**
 * Colour mathematics for the design checks: WCAG 2 contrast, OKLab distance and simulated
 * colour-vision deficiency. Pure functions, no DOM.
 *
 * Sources: WCAG 2.2 "relative luminance" and "contrast ratio" definitions; Björn Ottosson,
 * "A perceptual color space for image processing" (OKLab, 2020); Machado, Oliveira and
 * Fernandes, "A Physiologically-based Model for Simulation of Color Vision Deficiency"
 * (IEEE TVCG 2009), matrices for severity 1.0.
 */

export type Rgb = readonly [number, number, number];

/** Parses `#rgb` or `#rrggbb` into 0..1 sRGB components. */
export function parseHex(hex: string): Rgb {
  const m = /^#([0-9a-f]{3}|[0-9a-f]{6})$/i.exec(hex.trim());
  if (m?.[1] === undefined) throw new Error(`not a hex colour: ${hex}`);
  let h = m[1];
  if (h.length === 3) h = h.replace(/./g, '$&$&');
  const n = Number.parseInt(h, 16);
  return [((n >> 16) & 255) / 255, ((n >> 8) & 255) / 255, (n & 255) / 255];
}

export function toHex(rgb: Rgb): string {
  return `#${rgb
    .map((c) =>
      Math.round(Math.min(1, Math.max(0, c)) * 255)
        .toString(16)
        .padStart(2, '0'),
    )
    .join('')}`;
}

function srgbToLinear(c: number): number {
  return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
}

function linearToSrgb(c: number): number {
  const v = Math.min(1, Math.max(0, c));
  return v <= 0.0031308 ? v * 12.92 : 1.055 * v ** (1 / 2.4) - 0.055;
}

export function toLinear(rgb: Rgb): Rgb {
  return [srgbToLinear(rgb[0]), srgbToLinear(rgb[1]), srgbToLinear(rgb[2])];
}

/** WCAG 2 relative luminance of an sRGB colour. */
export function relativeLuminance(hex: string): number {
  const [r, g, b] = toLinear(parseHex(hex));
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}

/** WCAG 2 contrast ratio, 1..21. */
export function contrastRatio(a: string, b: string): number {
  const la = relativeLuminance(a);
  const lb = relativeLuminance(b);
  const [hi, lo] = la > lb ? [la, lb] : [lb, la];
  return (hi + 0.05) / (lo + 0.05);
}

export type Oklab = readonly [number, number, number];

/** OKLab from linear sRGB. */
export function linearToOklab([r, g, b]: Rgb): Oklab {
  const l = Math.cbrt(0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b);
  const m = Math.cbrt(0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b);
  const s = Math.cbrt(0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b);
  return [
    0.2104542553 * l + 0.793617785 * m - 0.0040720468 * s,
    1.9779984951 * l - 2.428592205 * m + 0.4505937099 * s,
    0.0259040371 * l + 0.7827717662 * m - 0.808675766 * s,
  ];
}

export function hexToOklab(hex: string): Oklab {
  return linearToOklab(toLinear(parseHex(hex)));
}

/** OKLCH lightness and chroma. */
export function oklch(hex: string): { l: number; c: number; hDeg: number } {
  const [l, a, b] = hexToOklab(hex);
  const hDeg = (Math.atan2(b, a) * 180) / Math.PI;
  return { l, c: Math.hypot(a, b), hDeg: hDeg < 0 ? hDeg + 360 : hDeg };
}

/** Euclidean distance in OKLab, scaled by 100 (the usual "ΔE OK" units). */
export function deltaEOk(a: Oklab, b: Oklab): number {
  return 100 * Math.hypot(a[0] - b[0], a[1] - b[1], a[2] - b[2]);
}

export type Deficiency = 'protanopia' | 'deuteranopia' | 'tritanopia';

type Matrix3 = readonly [Rgb, Rgb, Rgb];

/** Machado et al. 2009, severity 1.0, applied to linear RGB. */
const MACHADO_2009: Record<Deficiency, Matrix3> = {
  protanopia: [
    [0.152286, 1.052583, -0.204868],
    [0.114503, 0.786281, 0.099216],
    [-0.003882, -0.048116, 1.051998],
  ],
  deuteranopia: [
    [0.367322, 0.860646, -0.227968],
    [0.280085, 0.672501, 0.047413],
    [-0.01182, 0.04294, 0.968881],
  ],
  tritanopia: [
    [1.255528, -0.076749, -0.178779],
    [-0.078411, 0.930809, 0.147602],
    [0.004733, 0.691367, 0.3039],
  ],
};

/** Simulated appearance, as linear RGB clamped to the displayable range. */
export function simulateLinear(hex: string, kind: Deficiency): Rgb {
  const lin = toLinear(parseHex(hex));
  const m = MACHADO_2009[kind];
  const row = (r: Rgb): number =>
    Math.min(1, Math.max(0, r[0] * lin[0] + r[1] * lin[1] + r[2] * lin[2]));
  return [row(m[0]), row(m[1]), row(m[2])];
}

export function simulateHex(hex: string, kind: Deficiency): string {
  const [r, g, b] = simulateLinear(hex, kind);
  return toHex([linearToSrgb(r), linearToSrgb(g), linearToSrgb(b)]);
}

/** ΔE OK between two colours as seen with the given deficiency (or normal vision). */
export function separation(a: string, b: string, kind: Deficiency | 'normal'): number {
  if (kind === 'normal') return deltaEOk(hexToOklab(a), hexToOklab(b));
  return deltaEOk(linearToOklab(simulateLinear(a, kind)), linearToOklab(simulateLinear(b, kind)));
}
