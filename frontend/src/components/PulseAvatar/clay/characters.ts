/**
 * Procedural clay characters for the `plush` avatar family.
 *
 * Each character is a closed 2D silhouette (clockwise, x right / y up, roughly in
 * [-1.1, 1.1]) that `shell.ts` inflates into a soft 3D body, plus the layout of the face
 * drawn on its front surface. Colors are sRGB hex numbers consumed by three.js.
 */

export type ClayPoint = readonly [number, number]

export type ClayEyeLayout = readonly [x: number, y: number]

export type ClayAccessory = 'monocle' | 'sprout' | 'bowtie' | 'bunny-ears' | 'none'

export type ClayQuirk = 'wink' | 'flicker' | 'ear-twitch' | 'none'

export interface ClayCharacterSpec {
  readonly id: string
  readonly contour: readonly ClayPoint[]
  /** Center and radii of the inner ellipse the silhouette is blended from. */
  readonly centerY: number
  readonly rx: number
  readonly ry: number
  /** Half thickness of the body along z. */
  readonly depth: number
  /** How strongly the silhouette rim bends the normals (0..1). */
  readonly edgeLight: number
  readonly colors: {
    readonly top: number
    readonly bottom: number
    readonly rim: number
    readonly fill: number
    readonly sheen: number
    readonly blush: number
    readonly glow: number
  }
  readonly face: {
    readonly eyes: readonly [ClayEyeLayout, ClayEyeLayout]
    readonly eyeScale: number
    readonly cheeks: readonly [ClayEyeLayout, ClayEyeLayout]
    readonly blushWidth: number
    /** x, y, width, depth of the resting smile. */
    readonly smile: readonly [number, number, number, number]
  }
  readonly accessory: ClayAccessory
  readonly quirk: ClayQuirk
  /** Eyes sit on body-colored domes fused to the head (frog). */
  readonly eyeDomes?: boolean
  /** `ringed` eyes have a white sclera around the black pupil. */
  readonly eyeStyle?: 'plain' | 'ringed'
  /** Optional lighter patch on the lower front (frog belly). */
  readonly belly?: { readonly x: number; readonly y: number; readonly rx: number; readonly ry: number; readonly color: number }
}

function polar(count: number, radius: (theta: number) => number): ClayPoint[] {
  const points: ClayPoint[] = []
  for (let i = 0; i < count; i++) {
    // Clockwise from the top, matching the hand-authored contours.
    const theta = Math.PI / 2 - (i / count) * Math.PI * 2
    const r = radius(theta)
    points.push([r * Math.cos(theta), r * Math.sin(theta)])
  }
  return points
}

function ellipseRadius(theta: number, a: number, b: number): number {
  const c = Math.cos(theta)
  const s = Math.sin(theta)
  return (a * b) / Math.sqrt((b * c) ** 2 + (a * s) ** 2)
}

function angularBump(theta: number, center: number, width: number): number {
  let d = theta - center
  d = Math.atan2(Math.sin(d), Math.cos(d))
  return Math.exp(-(d * d) / (2 * width * width))
}

function chaikin(points: readonly ClayPoint[], iterations: number): ClayPoint[] {
  let current = points.slice()
  for (let pass = 0; pass < iterations; pass++) {
    const next: ClayPoint[] = []
    for (let i = 0; i < current.length; i++) {
      const [ax, ay] = current[i]
      const [bx, by] = current[(i + 1) % current.length]
      next.push([ax * 0.75 + bx * 0.25, ay * 0.75 + by * 0.25])
      next.push([ax * 0.25 + bx * 0.75, ay * 0.25 + by * 0.75])
    }
    current = next
  }
  return current
}

/**
 * Silhouette of a 2D signed distance field that is star-shaped around the origin: each ray
 * is bisected to the zero crossing. Lets shapes be built from smooth unions.
 */
function sdfContour(count: number, sdf: (x: number, y: number) => number): ClayPoint[] {
  return polar(count, (theta) => {
    const c = Math.cos(theta)
    const s = Math.sin(theta)
    let low = 0
    let high = 2
    for (let step = 0; step < 32; step++) {
      const mid = (low + high) / 2
      if (sdf(mid * c, mid * s) < 0) low = mid
      else high = mid
    }
    return (low + high) / 2
  })
}

function smoothUnion(a: number, b: number, k: number): number {
  const h = Math.max(k - Math.abs(a - b), 0) / k
  return Math.min(a, b) - (h * h * k) / 4
}

/**
 * One soft frog head: a bottom-heavy rounded body whose top swells into two broad, low
 * eye bumps (one silhouette, no separate parts).
 */
function frogHead(x: number, y: number): number {
  const lift = Math.max(0, Math.min(1, (y + 0.3) / 0.7))
  const width = 1.03 - 0.22 * lift * lift
  const nx = x / width
  const ny = (y + 0.14) / (y < -0.14 ? 0.54 : 0.58)
  const power = 2.55
  const head = ((Math.abs(nx) ** power + Math.abs(ny) ** power) ** (1 / power) - 1) * 0.55
  const bump = (cx: number): number => Math.hypot((x - cx) / 1.03, y - 0.42) - 0.3
  return smoothUnion(smoothUnion(head, bump(-0.45), 0.2), bump(0.45), 0.2)
}

function shift(points: readonly ClayPoint[], dy: number): ClayPoint[] {
  return points.map(([x, y]) => [x, y + dy] as const)
}

function decimate(points: readonly ClayPoint[], keep: number): ClayPoint[] {
  const step = points.length / keep
  const out: ClayPoint[] = []
  for (let i = 0; i < keep; i++) out.push(points[Math.floor(i * step)])
  return out
}

function starContour(): ClayPoint[] {
  const profile: ReadonlyArray<readonly [number, number]> = [
    [-36, 0.65], [-26, 0.7], [-15, 0.86], [-7, 1.03],
    [0, 1.075], [7, 1.03], [15, 0.86], [26, 0.7],
  ]
  const out: ClayPoint[] = []
  for (let tip = 0; tip < 5; tip++) {
    for (const [offset, radius] of profile) {
      const angle = ((94 - tip * 72 - offset) * Math.PI) / 180
      out.push([radius * Math.cos(angle), radius * 0.98 * Math.sin(angle)])
    }
  }
  return out
}

function heartContour(): ClayPoint[] {
  const raw: ClayPoint[] = []
  const samples = 72
  for (let i = 0; i < samples; i++) {
    const t = (i / samples) * Math.PI * 2
    const x = 16 * Math.sin(t) ** 3
    const y = 13 * Math.cos(t) - 5 * Math.cos(2 * t) - 2 * Math.cos(3 * t) - Math.cos(4 * t)
    raw.push([(x / 16) * 0.98, (y / 16) * 0.98 + 0.13])
  }
  // Soften the bottom tip and the top notch so the inflated body reads as clay.
  return decimate(chaikin(raw, 2), 44)
}

const CLOUD_CONTOUR: readonly ClayPoint[] = [
  [-1.054, -0.12], [-0.998, 0.079], [-0.861, 0.205], [-0.748, 0.232],
  [-0.73, 0.384], [-0.618, 0.522], [-0.468, 0.558], [-0.372, 0.539],
  [-0.328, 0.692], [-0.194, 0.806], [-0.025, 0.821], [0.131, 0.741],
  [0.205, 0.62], [0.35, 0.646], [0.5, 0.582], [0.571, 0.455],
  [0.593, 0.379], [0.74, 0.382], [0.866, 0.295], [0.912, 0.145],
  [0.999, 0.057], [1.053, -0.102], [1.017, -0.27], [0.913, -0.388],
  [0.797, -0.429], [0.704, -0.541], [0.554, -0.592], [0.403, -0.566],
  [0.281, -0.655], [0.109, -0.684], [-0.075, -0.643], [-0.241, -0.67],
  [-0.417, -0.639], [-0.535, -0.557], [-0.677, -0.564], [-0.808, -0.51],
  [-0.889, -0.402], [-1.006, -0.309],
]

export const CLAY_CHARACTERS = {
  cloud: {
    id: 'cloud',
    contour: CLOUD_CONTOUR,
    centerY: -0.07,
    rx: 0.89,
    ry: 0.56,
    depth: 0.55,
    edgeLight: 0.43,
    colors: {
      top: 0xf6f0ff, bottom: 0xa48cf0, rim: 0x9d7bff, fill: 0x6f63c9,
      sheen: 0xe8dcff, blush: 0xff8fc4, glow: 0xb99bff,
    },
    face: {
      eyes: [[-0.23, 0.035], [0.235, 0.035]],
      eyeScale: 1,
      cheeks: [[-0.428, -0.15], [0.447, -0.15]],
      blushWidth: 0.13,
      smile: [-0.025, -0.152, 0.175, 0.05],
    },
    accessory: 'monocle',
    quirk: 'none',
  },
  star: {
    id: 'star',
    contour: starContour(),
    centerY: -0.018,
    rx: 0.59,
    ry: 0.59,
    depth: 0.425,
    edgeLight: 0.19,
    colors: {
      top: 0xffe0a0, bottom: 0xf08f3e, rim: 0xff9a3d, fill: 0xb8624a,
      sheen: 0xfff0cf, blush: 0xff7b6b, glow: 0xffc46b,
    },
    face: {
      eyes: [[-0.207, 0.036], [0.205, 0.036]],
      eyeScale: 0.95,
      cheeks: [[-0.356, -0.123], [0.365, -0.123]],
      blushWidth: 0.12,
      smile: [0.006, -0.13, 0.21, 0.072],
    },
    accessory: 'none',
    quirk: 'wink',
  },
  drop: {
    id: 'drop',
    // Symmetric teardrop: a round base with a soft, upright tip.
    contour: shift(
      decimate(
        chaikin(
          polar(72, (t) => {
            const tip = angularBump(t, Math.PI / 2, 0.3)
            const base = ellipseRadius(t, 0.72, 0.66) * (1 - 0.05 * angularBump(t, -Math.PI / 2, 0.7))
            return base + 0.5 * tip * tip
          }),
          1,
        ),
        52,
      ),
      -0.16,
    ),
    centerY: -0.2,
    rx: 0.66,
    ry: 0.56,
    depth: 0.5,
    edgeLight: 0.3,
    colors: {
      top: 0xa6f7ea, bottom: 0x2fa9bb, rim: 0x35c2ff, fill: 0x2f7d9a,
      sheen: 0xd6fff7, blush: 0x7fb6ff, glow: 0x6fe3dc,
    },
    face: {
      eyes: [[-0.235, -0.12], [0.235, -0.12]],
      eyeScale: 1,
      cheeks: [[-0.43, -0.29], [0.43, -0.29]],
      blushWidth: 0.11,
      smile: [0, -0.29, 0.17, 0.05],
    },
    accessory: 'none',
    quirk: 'none',
  },
  heart: {
    id: 'heart',
    contour: heartContour(),
    centerY: -0.04,
    rx: 0.64,
    ry: 0.56,
    depth: 0.48,
    edgeLight: 0.3,
    colors: {
      top: 0xffb1c8, bottom: 0xe04378, rim: 0xff4f8b, fill: 0x9c3d6e,
      sheen: 0xffe1ea, blush: 0xff3f6c, glow: 0xff8fb3,
    },
    face: {
      eyes: [[-0.22, 0.02], [0.22, 0.02]],
      eyeScale: 0.95,
      cheeks: [[-0.4, -0.15], [0.4, -0.15]],
      blushWidth: 0.11,
      smile: [0, -0.15, 0.17, 0.052],
    },
    accessory: 'none',
    quirk: 'none',
  },
  frog: {
    id: 'frog',
    // Lime felt head with soft eye bumps and a satin bow tie (see the reference render).
    contour: sdfContour(72, frogHead),
    centerY: -0.06,
    rx: 0.96,
    ry: 0.66,
    depth: 0.56,
    edgeLight: 0.32,
    colors: {
      top: 0xd2f562, bottom: 0x7fb52f, rim: 0xe3ff7a, fill: 0x4f7f1c,
      sheen: 0xf0ffc4, blush: 0xffa27a, glow: 0xd4ff6a,
    },
    face: {
      eyes: [[-0.46, 0.37], [0.46, 0.37]],
      eyeScale: 1.1,
      cheeks: [[-0.58, 0.0], [0.58, 0.0]],
      blushWidth: 0.14,
      smile: [0, 0.05, 0.17, 0.045],
    },
    accessory: 'bowtie',
    quirk: 'none',
  },
  pebble: {
    id: 'pebble',
    contour: polar(48, (t) => {
      const c = Math.abs(Math.cos(t))
      const s = Math.abs(Math.sin(t))
      const n = 2.7
      const r = 1 / ((c / 0.95) ** n + (s / 0.74) ** n) ** (1 / n)
      return r * (1 + 0.035 * Math.sin(t * 2 + 0.6))
    }),
    centerY: 0,
    rx: 0.82,
    ry: 0.63,
    depth: 0.5,
    edgeLight: 0.3,
    colors: {
      top: 0xe6dff3, bottom: 0x887cab, rim: 0xb59cff, fill: 0x5d567d,
      sheen: 0xf6f2ff, blush: 0xff9fc0, glow: 0xc9b8ff,
    },
    face: {
      eyes: [[-0.24, 0.05], [0.24, 0.05]],
      eyeScale: 0.95,
      cheeks: [[-0.44, -0.13], [0.44, -0.13]],
      blushWidth: 0.12,
      smile: [0, -0.13, 0.17, 0.05],
    },
    accessory: 'sprout',
    quirk: 'none',
  },
  flame: {
    id: 'flame',
    contour: shift(
      decimate(
        chaikin(
          polar(84, (t) => {
            const tip = angularBump(t, Math.PI / 2 + 0.08, 0.3)
            const flickLeft = angularBump(t, Math.PI / 2 + 0.78, 0.12)
            const flickRight = angularBump(t, Math.PI / 2 - 0.62, 0.11)
            return ellipseRadius(t, 0.7, 0.6) + 0.56 * tip * tip + 0.2 * flickLeft + 0.13 * flickRight
          }),
          1,
        ),
        56,
      ),
      -0.1,
    ),
    centerY: -0.16,
    rx: 0.64,
    ry: 0.5,
    depth: 0.5,
    edgeLight: 0.3,
    colors: {
      top: 0xff6a35, bottom: 0xffd75e, rim: 0xff3b2b, fill: 0xa8392e,
      sheen: 0xfff0c2, blush: 0xff3f62, glow: 0xffa04d,
    },
    face: {
      eyes: [[-0.215, -0.14], [0.215, -0.14]],
      eyeScale: 0.95,
      cheeks: [[-0.4, -0.31], [0.4, -0.31]],
      blushWidth: 0.11,
      smile: [0, -0.31, 0.17, 0.05],
    },
    accessory: 'none',
    quirk: 'flicker',
  },
  bunny: {
    id: 'bunny',
    // Round mochi body; the ears are separate 3D parts (see bunny-ears).
    contour: polar(56, (t) => ellipseRadius(t, 0.9, 0.7) * (1 - 0.06 * angularBump(t, -Math.PI / 2, 0.7))),
    centerY: -0.03,
    rx: 0.86,
    ry: 0.66,
    depth: 0.54,
    edgeLight: 0.32,
    colors: {
      top: 0xffe0ea, bottom: 0xee9fb8, rim: 0xff9cc0, fill: 0x9e6f8f,
      sheen: 0xfff3f6, blush: 0xff7fa8, glow: 0xffc2d6,
    },
    face: {
      eyes: [[-0.25, -0.02], [0.25, -0.02]],
      eyeScale: 0.95,
      cheeks: [[-0.45, -0.19], [0.45, -0.19]],
      blushWidth: 0.12,
      smile: [0, -0.19, 0.15, 0.045],
    },
    accessory: 'bunny-ears',
    quirk: 'ear-twitch',
  },
} as const satisfies Record<string, ClayCharacterSpec>

export type ClayCharacterId = keyof typeof CLAY_CHARACTERS

export const CLAY_CHARACTER_IDS = Object.keys(CLAY_CHARACTERS) as ClayCharacterId[]

export function getClayCharacter(id: string): ClayCharacterSpec {
  return (CLAY_CHARACTERS as Record<string, ClayCharacterSpec>)[id] ?? CLAY_CHARACTERS.cloud
}
