/**
 * A living clay character: builds the three.js scene for one avatar instance (body, face,
 * accessory, state effects, contact shadow) and animates it every frame from a mood.
 *
 * Everything that moves is driven by critically damped springs, so switching moods blends
 * instead of cutting. Time-based motion (breathing, bobbing, blinking, glances) runs on phase
 * accumulators so changing a frequency never makes the body jump.
 */
import type * as THREE from 'three'
import type { ClayCharacterSpec } from './characters'
import type { ClayShell } from './shell'

type Three = typeof import('three')

export type ClayMood =
  | 'idle'
  | 'observing'
  | 'listening'
  | 'thinking'
  | 'working'
  | 'speaking'
  | 'happy'
  | 'sleeping'
  | 'alert'

type EyeMode = 'open' | 'closed' | 'happy'
type FxKind = 'none' | 'think' | 'work' | 'zzz' | 'sparkle' | 'alert'

interface MoodPose {
  lean: number
  tilt: number
  eyeWide: number
  eyes: EyeMode
  gazeX: number
  gazeY: number
  smile: number
  smileWidth: number
  mouth: number
  mouthRound: number
  talk: number
  bob: number
  bobHz: number
  breath: number
  breathHz: number
  sway: number
  hop: number
  scan: number
  blush: number
  fx: FxKind
}

const BASE_POSE: MoodPose = {
  lean: 0,
  tilt: 0,
  eyeWide: 1,
  eyes: 'open',
  gazeX: 0,
  gazeY: 0,
  smile: 1,
  smileWidth: 1,
  mouth: 0,
  mouthRound: 0,
  talk: 0,
  bob: 0.022,
  bobHz: 0.42,
  breath: 0.018,
  breathHz: 0.32,
  sway: 0.05,
  hop: 0,
  scan: 0,
  blush: 0.7,
  fx: 'none',
}

const POSES: Record<ClayMood, MoodPose> = {
  idle: BASE_POSE,
  observing: { ...BASE_POSE, scan: 1, sway: 0.08, smile: 0.8 },
  listening: { ...BASE_POSE, lean: 0.1, eyeWide: 1.12, smile: 0.85, bob: 0.012, bobHz: 0.8 },
  thinking: {
    ...BASE_POSE,
    tilt: 0.13,
    eyeWide: 0.92,
    gazeX: 0.026,
    gazeY: 0.032,
    smile: 0.3,
    smileWidth: 0.7,
    bob: 0.012,
    bobHz: 0.28,
    sway: 0.03,
    fx: 'think',
  },
  working: {
    ...BASE_POSE,
    lean: 0.06,
    eyeWide: 0.74,
    gazeY: -0.014,
    smile: 0.6,
    smileWidth: 0.85,
    bob: 0.03,
    bobHz: 1.7,
    breath: 0.01,
    sway: 0.02,
    fx: 'work',
  },
  speaking: { ...BASE_POSE, smile: 0.55, talk: 1, bob: 0.016, bobHz: 0.9 },
  happy: { ...BASE_POSE, eyes: 'happy', smile: 1.35, smileWidth: 1.15, hop: 1, blush: 1, sway: 0.1, fx: 'sparkle' },
  sleeping: {
    ...BASE_POSE,
    eyes: 'closed',
    lean: -0.06,
    tilt: -0.09,
    smile: 0.35,
    smileWidth: 0.75,
    bob: 0,
    breath: 0.042,
    breathHz: 0.2,
    sway: 0,
    blush: 0.5,
    fx: 'zzz',
  },
  alert: {
    ...BASE_POSE,
    eyeWide: 1.26,
    smile: 0,
    mouth: 0.55,
    mouthRound: 1,
    bob: 0.024,
    bobHz: 2.3,
    sway: 0.02,
    fx: 'alert',
  },
}

class Spring {
  value: number
  target: number
  velocity = 0
  constructor(
    value: number,
    private readonly stiffness = 140,
    private readonly damping = 20,
  ) {
    this.value = value
    this.target = value
  }
  step(dt: number): number {
    const acceleration = this.stiffness * (this.target - this.value) - this.damping * this.velocity
    this.velocity += acceleration * dt
    this.value += this.velocity * dt
    return this.value
  }
  snap(): void {
    this.value = this.target
    this.velocity = 0
  }
}

function clamp(value: number, min: number, max: number): number {
  return value < min ? min : value > max ? max : value
}

function smoothstep(edge0: number, edge1: number, x: number): number {
  const t = clamp((x - edge0) / (edge1 - edge0), 0, 1)
  return t * t * (3 - 2 * t)
}

function randomBetween(min: number, max: number): number {
  return min + Math.random() * (max - min)
}

/** Assets shared by every rig on the stage (never disposed by a rig). */
export interface ClaySharedAssets {
  sphere: THREE.SphereGeometry
  disc: THREE.CircleGeometry
  radial: THREE.Texture
  glyphZ: THREE.Texture
  glyphAlert: THREE.Texture
  glyphSparkle: THREE.Texture
  shellGeometry: (spec: ClayCharacterSpec) => { geometry: THREE.BufferGeometry; shell: ClayShell }
}

interface EyeRig {
  look: THREE.Group
  open: THREE.Group
  closed: THREE.Object3D
  happy: THREE.Object3D
  openSpring: Spring
  closedSpring: Spring
  happySpring: Spring
}

interface FxRig {
  group: THREE.Group
  amount: Spring
  update: (time: number, amount: number) => void
}

export interface ClayFrameOptions {
  /** False renders a still, settled pose (reduced motion). */
  animated: boolean
  /** Tiny avatars skip effects and pointer tracking. */
  compact: boolean
}

export class ClayRig {
  readonly scene: THREE.Scene
  readonly camera: THREE.PerspectiveCamera

  private readonly three: Three
  private readonly spec: ClayCharacterSpec
  private readonly root: THREE.Group
  private readonly body: THREE.Group
  private readonly shadow: THREE.Mesh
  private readonly shadowMaterial: THREE.MeshBasicMaterial
  private readonly bodyUniforms: { uTime: { value: number }; uFlicker: { value: number } }
  private readonly eyes: EyeRig[] = []
  private readonly smileGroup: THREE.Group
  private readonly mouthGroup: THREE.Group
  private readonly mouthInner: THREE.Mesh
  private readonly mouthTongue: THREE.Mesh
  private readonly blushMaterials: THREE.MeshBasicMaterial[] = []
  private readonly swingers: { object: THREE.Object3D; axis: 'x' | 'z'; spring: Spring; gain: number }[] = []
  private readonly fx = new Map<FxKind, FxRig>()
  private readonly ownedGeometries: THREE.BufferGeometry[] = []
  private readonly ownedMaterials: THREE.Material[] = []
  private readonly bounds: ClayShell['bounds']
  private readonly skin: THREE.MeshPhysicalMaterial
  /** Highest point including accessories (ears, sprout), for framing and effects. */
  private topExtent = 0
  private readonly ears: { pivot: THREE.Group; side: number; spring: Spring }[] = []

  private mood: ClayMood = 'idle'
  private moodSince = 0
  private pokeUntil = -1
  private audioTarget = 0
  private pointerX = 0
  private pointerY = 0
  private pointerStrength = 0
  private time = 0
  private bobPhase = Math.random() * 10
  private breathPhase = Math.random() * 10
  private swayPhase = Math.random() * 10
  private hopPhase = 0
  private talkPhase = 0
  private nextBlink = randomBetween(1.2, 3.5)
  private blinkStart = -10
  private doubleBlink = false
  private nextGlance = randomBetween(1.5, 4)
  private glanceX = 0
  private glanceY = 0
  private nextQuirk = randomBetween(4, 8)
  private winkUntil = -1
  private previousRootY = 0
  private compactFrame = false

  private readonly springs = {
    lean: new Spring(0, 90, 16),
    tilt: new Spring(0, 90, 16),
    yaw: new Spring(0, 60, 14),
    pitch: new Spring(0, 60, 14),
    eyeWide: new Spring(1, 180, 18),
    gazeX: new Spring(0, 260, 24),
    gazeY: new Spring(0, 260, 24),
    smile: new Spring(1, 160, 20),
    smileWidth: new Spring(1, 160, 20),
    mouth: new Spring(0, 520, 34),
    mouthRound: new Spring(0, 160, 20),
    talk: new Spring(0, 120, 20),
    bob: new Spring(0.022, 60, 14),
    bobHz: new Spring(0.42, 40, 12),
    breath: new Spring(0.018, 60, 14),
    breathHz: new Spring(0.32, 40, 12),
    sway: new Spring(0.05, 60, 14),
    hop: new Spring(0, 60, 14),
    scan: new Spring(0, 60, 14),
    blush: new Spring(0.7, 80, 16),
    squash: new Spring(0, 220, 11),
    audio: new Spring(0, 600, 40),
  }

  constructor(three: Three, spec: ClayCharacterSpec, assets: ClaySharedAssets) {
    this.three = three
    this.spec = spec
    const { geometry, shell } = assets.shellGeometry(spec)
    this.bounds = shell.bounds
    this.topExtent = shell.bounds.maxY
    const { colors } = spec

    this.scene = new three.Scene()
    this.scene.environmentIntensity = 0.34

    const key = new three.DirectionalLight(0xfff3e6, 2.1)
    key.position.set(-2.6, 3.4, 4.2)
    const fill = new three.DirectionalLight(colors.fill, 0.38)
    fill.position.set(3.2, -1.2, 2.4)
    const rim = new three.DirectionalLight(colors.rim, 2.6)
    rim.position.set(2.8, 2.2, -3.4)
    const rimLeft = new three.DirectionalLight(colors.glow, 1.1)
    rimLeft.position.set(-3, 0.4, -2.6)
    this.scene.add(key, fill, rim, rimLeft, new three.HemisphereLight(0xffffff, colors.fill, 0.22))

    this.root = new three.Group()
    this.scene.add(this.root)

    // Body pivots at its base so squash keeps it standing on the ground.
    const pivot = new three.Group()
    pivot.position.y = this.bounds.minY
    this.root.add(pivot)
    this.body = new three.Group()
    pivot.add(this.body)
    const content = new three.Group()
    content.position.y = -this.bounds.minY
    this.body.add(content)

    this.bodyUniforms = { uTime: { value: 0 }, uFlicker: { value: 0 } }
    this.skin = this.bodyMaterial(colors.top, true)
    content.add(new three.Mesh(geometry, this.skin))

    const face = new three.Group()
    content.add(face)
    this.buildEyes(face, shell, assets)
    const mouth = this.buildMouth(face, shell, assets)
    this.smileGroup = mouth.smile
    this.mouthGroup = mouth.group
    this.mouthInner = mouth.inner
    this.mouthTongue = mouth.tongue
    this.buildCheeks(face, shell, assets)
    this.buildAccessory(content, shell, assets)
    this.buildFx(assets)

    this.shadowMaterial = this.own(
      new three.MeshBasicMaterial({
        map: assets.radial,
        color: 0x04020a,
        transparent: true,
        opacity: 0.55,
        depthWrite: false,
      }),
    )
    const shadowWidth = (this.bounds.maxX - this.bounds.minX) * 0.92
    this.shadow = new three.Mesh(assets.disc, this.shadowMaterial)
    this.shadow.rotation.x = -Math.PI / 2
    this.shadow.position.set(0, this.bounds.minY - 0.035, 0.05)
    this.shadow.scale.set(shadowWidth * 0.5, shadowWidth * 0.2, 1)
    this.scene.add(this.shadow)

    this.camera = new three.PerspectiveCamera(22, 1, 0.1, 50)
    this.frameCamera()
  }

  setMood(mood: ClayMood): void {
    if (mood === this.mood) return
    this.mood = mood
    this.moodSince = this.time
    // A small squash on every change makes transitions read as a reaction.
    this.springs.squash.velocity -= mood === 'sleeping' ? 0.4 : 1.1
    if (mood === 'happy') this.hopPhase = 0.8
  }

  setAudioLevel(level: number): void {
    this.audioTarget = clamp(level, 0, 1)
  }

  setPointer(x: number, y: number, strength: number): void {
    this.pointerX = clamp(x, -1, 1)
    this.pointerY = clamp(y, -1, 1)
    this.pointerStrength = clamp(strength, 0, 1)
  }

  poke(): void {
    this.pokeUntil = this.time + 0.9
    this.springs.squash.velocity -= 2.2
    for (const ear of this.ears) ear.spring.velocity += 5
  }

  /** Advance the animation by `dt` seconds (or settle into a still pose when not animated). */
  update(dt: number, options: ClayFrameOptions): void {
    this.setCompact(options.compact)
    if (!options.animated) {
      this.settle()
      return
    }
    const step = Math.min(dt, 1 / 20)
    const substeps = Math.max(1, Math.ceil(step / (1 / 120)))
    const h = step / substeps
    for (let i = 0; i < substeps; i++) this.advance(h, options, true)
    this.apply(options, true)
  }

  dispose(): void {
    for (const geometry of this.ownedGeometries) geometry.dispose()
    for (const material of this.ownedMaterials) material.dispose()
    this.scene.clear()
  }

  // ---------------------------------------------------------------- animation

  private activeMood(): ClayMood {
    return this.time < this.pokeUntil ? 'happy' : this.mood
  }

  private settle(): void {
    const options: ClayFrameOptions = { animated: false, compact: true }
    for (let i = 0; i < 240; i++) this.advance(1 / 60, options, false)
    for (const spring of Object.values(this.springs)) spring.snap()
    for (const eye of this.eyes) {
      eye.openSpring.snap()
      eye.closedSpring.snap()
      eye.happySpring.snap()
    }
    this.apply(options, false)
  }

  private advance(dt: number, options: ClayFrameOptions, live: boolean): void {
    this.time += dt
    const mood = this.activeMood()
    const pose = POSES[mood]
    const s = this.springs
    const follow =
      live && !options.compact && (mood === 'idle' || mood === 'observing' || mood === 'listening' || mood === 'speaking')
    const pointer = follow ? this.pointerStrength : 0

    if (live) this.updateLife(mood, pose)

    s.lean.target = pose.lean
    s.tilt.target = pose.tilt
    s.yaw.target = this.pointerX * 0.32 * pointer
    // pointerY grows downward on screen, and a positive rotation.x tips the face down, so a
    // pointer above the avatar (negative y) must give a negative pitch to look up.
    s.pitch.target = this.pointerY * 0.16 * pointer
    s.eyeWide.target = pose.eyeWide
    const scanX = live ? Math.sin(this.time * 0.9) * 0.032 * s.scan.value : 0
    s.gazeX.target = pose.gazeX + this.glanceX + scanX + this.pointerX * 0.034 * pointer
    s.gazeY.target = pose.gazeY + this.glanceY - this.pointerY * 0.024 * pointer
    s.smile.target = pose.smile
    s.smileWidth.target = pose.smileWidth
    s.mouthRound.target = pose.mouthRound
    s.talk.target = pose.talk
    s.bob.target = live ? pose.bob : 0
    s.bobHz.target = pose.bobHz
    s.breath.target = live ? pose.breath : 0
    s.breathHz.target = pose.breathHz
    s.sway.target = live ? pose.sway : 0
    s.hop.target = live ? pose.hop : 0
    s.scan.target = pose.scan
    s.blush.target = pose.blush
    s.audio.target = this.audioTarget

    // Mouth: real audio wins; otherwise a syllable rhythm while speaking.
    this.talkPhase += dt * (9 + Math.sin(this.time * 1.7) * 2)
    const syllables =
      live ? Math.max(0, Math.sin(this.talkPhase) * 0.55 + Math.sin(this.talkPhase * 0.37 + 1.3) * 0.35 + 0.15) : 0
    const voice = s.audio.value > 0.03 ? clamp(s.audio.value * 1.35, 0, 1) : syllables
    s.mouth.target = pose.mouth * (1 - s.talk.value) + voice * s.talk.value

    for (const spring of Object.values(s)) spring.step(dt)

    this.bobPhase += dt * Math.PI * 2 * s.bobHz.value
    this.breathPhase += dt * Math.PI * 2 * s.breathHz.value
    this.swayPhase += dt * Math.PI * 2 * 0.23
    this.hopPhase += dt * 0.95

    // Eyes: blink, per-eye mode (wink overrides the left eye).
    const blinking = live ? this.blinkAmount() : 0
    this.eyes.forEach((eye, index) => {
      const winking = index === 0 && this.time < this.winkUntil
      const mode: EyeMode = winking ? 'happy' : pose.eyes
      eye.openSpring.target = mode === 'open' ? 1 - blinking : 0
      eye.closedSpring.target = mode === 'closed' ? 1 : 0
      eye.happySpring.target = mode === 'happy' ? 1 : 0
      eye.openSpring.step(dt)
      eye.closedSpring.step(dt)
      eye.happySpring.step(dt)
    })

    for (const swinger of this.swingers) swinger.spring.step(dt)
    for (const ear of this.ears) ear.spring.step(dt)
    for (const fx of this.fx.values()) {
      fx.amount.target = !options.compact && pose.fx === fxKindOf(fx, this.fx) ? 1 : 0
      fx.amount.step(dt)
    }
  }

  private updateLife(mood: ClayMood, pose: MoodPose): void {
    const t = this.time
    if (t >= this.nextBlink && pose.eyes === 'open') {
      this.blinkStart = t
      this.doubleBlink = Math.random() < 0.18
      this.nextBlink = t + (mood === 'working' ? randomBetween(1.2, 2.6) : randomBetween(2.4, 5.6))
    }
    if (t >= this.nextGlance) {
      const calm = mood === 'idle' || mood === 'speaking' || mood === 'listening'
      this.glanceX = calm && Math.random() < 0.7 ? randomBetween(-0.026, 0.026) : 0
      this.glanceY = calm && Math.random() < 0.5 ? randomBetween(-0.012, 0.018) : 0
      this.nextGlance = t + randomBetween(1.4, 4.2)
    }
    if (t >= this.nextQuirk) {
      if (this.spec.quirk === 'wink' && mood === 'idle') this.winkUntil = t + 0.55
      if (this.spec.quirk === 'ear-twitch' && mood !== 'sleeping' && this.ears.length > 0) {
        this.ears[Math.floor(Math.random() * this.ears.length)].spring.velocity += randomBetween(4, 7)
      }
      this.nextQuirk = t + randomBetween(5, 9)
    }
  }

  private blinkAmount(): number {
    const elapsed = this.time - this.blinkStart
    const duration = 0.13
    if (elapsed < duration) return Math.sin((elapsed / duration) * Math.PI)
    if (this.doubleBlink && elapsed > 0.2 && elapsed < 0.2 + duration) {
      return Math.sin(((elapsed - 0.2) / duration) * Math.PI)
    }
    return 0
  }

  private apply(options: ClayFrameOptions, live: boolean): void {
    const s = this.springs
    const hopCycle = this.hopPhase % 1
    let hop = 0
    let landing = 0
    if (live && s.hop.value > 0.01) {
      if (hopCycle < 0.42) hop = Math.sin((hopCycle / 0.42) * Math.PI) * 0.2
      else if (hopCycle < 0.58) landing = Math.sin(((hopCycle - 0.42) / 0.16) * Math.PI) * 0.09
      else if (hopCycle > 0.9) landing = Math.sin(((hopCycle - 0.9) / 0.1) * Math.PI) * 0.05
      hop *= s.hop.value
      landing *= s.hop.value
    }
    const bob = Math.sin(this.bobPhase) * s.bob.value
    const talkNod = s.talk.value * s.mouth.value * 0.018
    const rootY = bob + hop + talkNod
    this.root.position.y = rootY

    const breath = Math.sin(this.breathPhase) * s.breath.value
    const squash = s.squash.value * 0.18 + landing
    const stretch = hop * 0.25
    this.body.scale.set(1 - breath * 0.55 + squash * 0.7 - stretch * 0.4, 1 + breath - squash + stretch, 1 - breath * 0.4 + squash * 0.5)
    const sway = Math.sin(this.swayPhase) * s.sway.value
    this.body.rotation.set(s.lean.value + s.pitch.value, s.yaw.value + sway * 0.6, s.tilt.value + sway * 0.35)

    // Accessories lag behind body motion.
    const velocity = (rootY - this.previousRootY) * 60
    this.previousRootY = rootY
    for (const swinger of this.swingers) {
      swinger.spring.target = -velocity * swinger.gain * 0.25 + sway * swinger.gain
      swinger.object.rotation[swinger.axis] = swinger.spring.value
    }

    const lift = clamp(hop / 0.2, 0, 1)
    this.shadow.scale.x = ((this.bounds.maxX - this.bounds.minX) * 0.46) * (1 - lift * 0.3 + squash * 0.4)
    this.shadowMaterial.opacity = 0.55 * (1 - lift * 0.45)

    const wide = s.eyeWide.value
    for (const eye of this.eyes) {
      eye.look.position.set(clamp(s.gazeX.value, -0.05, 0.05), clamp(s.gazeY.value, -0.04, 0.045), 0)
      const open = Math.max(0, eye.openSpring.value)
      eye.open.visible = open > 0.03
      eye.open.scale.set(0.92 + wide * 0.08, Math.max(0.03, open) * wide, 1)
      const closed = clamp(eye.closedSpring.value, 0, 1.2)
      eye.closed.visible = closed > 0.03
      eye.closed.scale.setScalar(Math.max(0.03, closed))
      const happy = clamp(eye.happySpring.value, 0, 1.2)
      eye.happy.visible = happy > 0.03
      eye.happy.scale.setScalar(Math.max(0.03, happy))
    }

    const mouth = clamp(s.mouth.value, 0, 1)
    const round = clamp(s.mouthRound.value, 0, 1)
    const hideSmile = smoothstep(0.12, 0.32, mouth)
    this.smileGroup.visible = hideSmile < 0.97
    this.smileGroup.scale.set(Math.max(0.05, s.smileWidth.value * (1 - hideSmile)), s.smile.value, 1)
    this.mouthGroup.visible = mouth > 0.03
    const width = 0.05 + 0.026 * (1 - round) + mouth * 0.012
    const height = Math.max(0.004, mouth * (0.072 + round * 0.012))
    this.mouthInner.scale.set(width, height, 0.03)
    this.mouthTongue.scale.set(width * 0.62, height * 0.42, 0.022)
    this.mouthTongue.position.y = -height * 0.42

    for (const material of this.blushMaterials) material.opacity = clamp(s.blush.value, 0, 1) * 0.8

    this.bodyUniforms.uTime.value = this.time
    this.bodyUniforms.uFlicker.value = this.spec.quirk === 'flicker' && live ? (this.mood === 'sleeping' ? 0.35 : 1) : 0
    for (const ear of this.ears) {
      ear.pivot.rotation.z =
        -ear.side * 0.16 + ear.side * ear.spring.value * 0.3 + sway * 0.5 - velocity * 0.02 * ear.side
    }

    for (const fx of this.fx.values()) {
      const amount = clamp(fx.amount.value, 0, 1)
      fx.group.visible = !options.compact && amount > 0.02
      if (fx.group.visible) fx.update(this.time - this.moodSince, amount)
    }
  }

  // ---------------------------------------------------------------- building

  private own<T extends THREE.Material>(material: T): T {
    this.ownedMaterials.push(material)
    return material
  }

  private ownGeometry<T extends THREE.BufferGeometry>(geometry: T): T {
    this.ownedGeometries.push(geometry)
    return geometry
  }

  private bodyMaterial(color: number, vertexColors: boolean): THREE.MeshPhysicalMaterial {
    const three = this.three
    const material = this.own(
      new three.MeshPhysicalMaterial({
        color: vertexColors ? 0xffffff : color,
        vertexColors,
        roughness: 0.44,
        metalness: 0,
        specularIntensity: 0.24,
        envMapIntensity: 0.5,
        sheen: 0.24,
        sheenRoughness: 0.5,
        sheenColor: new three.Color(this.spec.colors.sheen),
        clearcoat: 0.1,
        clearcoatRoughness: 0.55,
      }),
    )
    const rimColor = new three.Color(this.spec.colors.glow)
    const uniforms = this.bodyUniforms
    material.onBeforeCompile = (shader) => {
      shader.uniforms.uTime = uniforms.uTime
      shader.uniforms.uFlicker = uniforms.uFlicker
      shader.uniforms.uRimColor = { value: rimColor }
      shader.vertexShader = shader.vertexShader
        .replace('#include <common>', '#include <common>\nuniform float uTime;\nuniform float uFlicker;')
        .replace(
          '#include <begin_vertex>',
          [
            '#include <begin_vertex>',
            'float flameMask = smoothstep(0.15, 1.0, position.y);',
            'transformed.x += uFlicker * flameMask * flameMask * (sin(uTime * 7.3 + position.y * 5.0) * 0.045 + sin(uTime * 13.1 + position.y * 9.0) * 0.015);',
          ].join('\n'),
        )
      shader.fragmentShader = shader.fragmentShader
        .replace('#include <common>', '#include <common>\nuniform vec3 uRimColor;')
        .replace(
          '#include <emissivemap_fragment>',
          [
            '#include <emissivemap_fragment>',
            'float rimFacing = clamp(dot(normal, normalize(vViewPosition)), 0.0, 1.0);',
            'totalEmissiveRadiance += uRimColor * pow(1.0 - rimFacing, 2.8) * 0.42;',
          ].join('\n'),
        )
    }
    material.customProgramCacheKey = () => 'clay-body-v1'
    return material
  }

  private inkMaterial(): THREE.MeshPhysicalMaterial {
    // Deep, crisp black: little environment so the eye never turns milky; the sharp
    // highlights are separate unlit meshes.
    return this.own(
      new this.three.MeshPhysicalMaterial({
        color: 0x0a0612,
        roughness: 0.3,
        metalness: 0,
        specularIntensity: 0.65,
        envMapIntensity: 0.16,
      }),
    )
  }

  /**
   * A body-colored part (eye dome, ear) baked in its parent's space, with vertex colors
   * taken from the same top/bottom gradient as the shell so the seam disappears.
   */
  private bodyPart(
    assets: ClaySharedAssets,
    material: THREE.Material,
    position: THREE.Vector3,
    scale: THREE.Vector3,
    rotationZ = 0,
    worldYOffset = 0,
    maxHeight = 1,
  ): THREE.Mesh {
    const three = this.three
    const geometry = this.ownGeometry(assets.sphere.clone())
    const matrix = new three.Matrix4().compose(
      position,
      new three.Quaternion().setFromEuler(new three.Euler(0, 0, rotationZ)),
      scale,
    )
    geometry.applyMatrix4(matrix)
    const positions = geometry.getAttribute('position')
    const colors = new Float32Array(positions.count * 3)
    const top = new three.Color(this.spec.colors.top)
    const bottom = new three.Color(this.spec.colors.bottom)
    const mixed = new three.Color()
    const span = Math.max(1e-6, this.bounds.maxY - this.bounds.minY)
    for (let i = 0; i < positions.count; i++) {
      const h = clamp((positions.getY(i) + worldYOffset - this.bounds.minY) / span, 0, maxHeight)
      mixed.copy(bottom).lerp(top, h * h * (3 - 2 * h))
      colors[i * 3] = mixed.r
      colors[i * 3 + 1] = mixed.g
      colors[i * 3 + 2] = mixed.b
    }
    geometry.setAttribute('color', new three.BufferAttribute(colors, 3))
    return new three.Mesh(geometry, material)
  }

  private decal(
    assets: ClaySharedAssets,
    shell: ClayShell,
    x: number,
    y: number,
    width: number,
    height: number,
    color: number,
    opacity: number,
  ): THREE.Mesh {
    const material = this.own(
      new this.three.MeshBasicMaterial({
        map: assets.radial,
        color,
        transparent: true,
        opacity,
        depthWrite: false,
        toneMapped: false,
      }),
    )
    const mesh = new this.three.Mesh(assets.disc, material)
    mesh.position.set(x, y, shell.front(x, y) + 0.005)
    this.orientTo(mesh, shell.frontNormal(x, y), 0.9)
    mesh.scale.set(width, height, 1)
    return mesh
  }

  private stroke(points: THREE.Vector3[], radius: number, material: THREE.Material, assets: ClaySharedAssets): THREE.Group {
    const three = this.three
    const group = new three.Group()
    const curve = new three.CatmullRomCurve3(points)
    group.add(new three.Mesh(this.ownGeometry(new three.TubeGeometry(curve, 28, radius, 10, false)), material))
    for (const end of [points[0], points[points.length - 1]]) {
      const cap = new three.Mesh(assets.sphere, material)
      cap.position.copy(end)
      cap.scale.setScalar(radius)
      group.add(cap)
    }
    return group
  }

  private orientTo(object: THREE.Object3D, normal: readonly [number, number, number], strength = 0.75): void {
    const three = this.three
    const forward = new three.Vector3(0, 0, 1)
    const target = new three.Vector3(normal[0], normal[1], normal[2]).lerp(forward, 1 - strength).normalize()
    object.quaternion.setFromUnitVectors(forward, target)
  }

  private buildEyes(face: THREE.Group, shell: ClayShell, assets: ClaySharedAssets): void {
    const three = this.three
    const ink = this.inkMaterial()
    const highlight = this.own(new three.MeshBasicMaterial({ color: 0xffffff, toneMapped: false }))
    const highlightSoft = this.own(
      new three.MeshBasicMaterial({ color: 0xffffff, transparent: true, opacity: 0.85, toneMapped: false }),
    )
    const shadowColor = new three.Color(this.spec.colors.bottom).multiplyScalar(0.45).getHex()
    const domes = this.spec.eyeDomes === true
    const ringed = this.spec.eyeStyle === 'ringed'
    const sclera = ringed
      ? this.own(
          new three.MeshPhysicalMaterial({ color: 0xfbfaf6, roughness: 0.3, clearcoat: 0.5, clearcoatRoughness: 0.2 }),
        )
      : null

    this.spec.face.eyes.forEach(([x, y]) => {
      const s = this.spec.face.eyeScale
      const anchor = new three.Group()
      if (domes) {
        // Eye domes fused into the top of the body, colored by the same gradient.
        const radius = 0.28
        const center = new three.Vector3(x, y, 0.03)
        const scale = new three.Vector3(radius, radius * 0.95, radius * 0.72)
        face.add(this.bodyPart(assets, this.skin, center, scale))
        const direction = new three.Vector3(x * 0.12, 0.04, 1).normalize()
        anchor.position.set(
          center.x + direction.x * scale.x * 0.98,
          center.y + direction.y * scale.y * 0.98,
          center.z + direction.z * scale.z * 0.98,
        )
        this.orientTo(anchor, [direction.x, direction.y, direction.z], 1)
      } else {
        anchor.position.set(x, y, shell.front(x, y))
        // Mostly face the viewer: following steep slopes (eye bumps) foreshortens the eye.
        this.orientTo(anchor, shell.frontNormal(x, y), 0.4)
        // Soft contact shadow so the eye sits in the clay instead of floating on it.
        face.add(this.decal(assets, shell, x + 0.006, y - 0.03, 0.135 * s, 0.11 * s, shadowColor, 0.32))
      }
      face.add(anchor)

      const look = new three.Group()
      anchor.add(look)
      const open = new three.Group()
      look.add(open)
      const ball = new three.Mesh(assets.sphere, ink)
      ball.position.z = -0.008 * s
      ball.scale.set(0.1 * s, 0.12 * s, 0.062 * s)
      const shine = new three.Mesh(assets.disc, highlight)
      shine.position.set(-0.03 * s, 0.045 * s, 0.056 * s)
      shine.scale.set(0.03 * s, 0.036 * s, 1)
      shine.rotation.z = 0.5
      const shineSmall = new three.Mesh(assets.disc, highlightSoft)
      shineSmall.position.set(0.035 * s, -0.04 * s, 0.05 * s)
      shineSmall.scale.set(0.013 * s, 0.014 * s, 1)
      open.add(ball, shine, shineSmall)
      if (sclera) {
        const white = new three.Mesh(assets.sphere, sclera)
        white.position.z = -0.024 * s
        white.scale.set(0.148 * s, 0.162 * s, 0.05 * s)
        open.add(white)
      }

      const arc = (sign: number, depth: number): THREE.Group => {
        const points: THREE.Vector3[] = []
        for (let i = 0; i <= 12; i++) {
          const v = i / 12
          points.push(
            new three.Vector3(
              (v - 0.5) * 0.19 * s,
              (sign * Math.sin(v * Math.PI) * depth - sign * depth * 0.35) * s,
              0.018 * s,
            ),
          )
        }
        return this.stroke(points, 0.02 * s, ink, assets)
      }
      const closed = arc(-1, 0.032)
      const happy = arc(1, 0.058)
      anchor.add(closed, happy)

      this.eyes.push({
        look,
        open,
        closed,
        happy,
        openSpring: new Spring(1, 420, 30),
        closedSpring: new Spring(0, 200, 22),
        happySpring: new Spring(0, 220, 20),
      })
    })
  }

  private buildMouth(
    face: THREE.Group,
    shell: ClayShell,
    assets: ClaySharedAssets,
  ): { smile: THREE.Group; group: THREE.Group; inner: THREE.Mesh; tongue: THREE.Mesh } {
    const three = this.three
    const [sx, sy, width, depth] = this.spec.face.smile
    const ink = this.inkMaterial()
    const pivot = new three.Vector3(sx, sy, shell.front(sx, sy))
    const smile = new three.Group()
    smile.position.copy(pivot)
    const points: THREE.Vector3[] = []
    for (let i = 0; i <= 14; i++) {
      const v = i / 14
      const x = sx + (v - 0.5) * width
      const y = sy - Math.sin(v * Math.PI) * depth
      points.push(new three.Vector3(x - sx, y - sy + depth * 0.5, shell.front(x, y) + 0.013 - pivot.z))
    }
    smile.add(this.stroke(points, 0.016, ink, assets))
    face.add(smile)

    const my = sy - depth * 0.55
    const group = new three.Group()
    group.position.set(sx, my, shell.front(sx, my) - 0.004)
    this.orientTo(group, shell.frontNormal(sx, my))
    const inner = new three.Mesh(
      assets.sphere,
      this.own(new three.MeshStandardMaterial({ color: 0x2c1030, roughness: 0.55 })),
    )
    const tongue = new three.Mesh(
      assets.sphere,
      this.own(new three.MeshStandardMaterial({ color: 0xff7d98, roughness: 0.45 })),
    )
    tongue.position.z = 0.012
    group.add(inner, tongue)
    face.add(group)
    return { smile, group, inner, tongue }
  }

  private buildCheeks(face: THREE.Group, shell: ClayShell, assets: ClaySharedAssets): void {
    const three = this.three
    for (const [x, y] of this.spec.face.cheeks) {
      const material = this.own(
        new three.MeshBasicMaterial({
          map: assets.radial,
          color: this.spec.colors.blush,
          transparent: true,
          opacity: 0.6,
          depthWrite: false,
          toneMapped: false,
        }),
      )
      this.blushMaterials.push(material)
      const cheek = new three.Mesh(assets.disc, material)
      cheek.position.set(x, y, shell.front(x, y) + 0.006)
      this.orientTo(cheek, shell.frontNormal(x, y), 0.9)
      cheek.scale.set(this.spec.face.blushWidth, 0.064, 1)
      face.add(cheek)
    }
    const belly = this.spec.belly
    if (belly) face.add(this.decal(assets, shell, belly.x, belly.y, belly.rx, belly.ry, belly.color, 0.55))
  }

  private buildAccessory(content: THREE.Group, shell: ClayShell, assets: ClaySharedAssets): void {
    const three = this.three
    if (this.spec.accessory === 'monocle') {
      const [ex, ey] = this.spec.face.eyes[1]
      const frame = this.own(new three.MeshStandardMaterial({ color: 0x4b3b6e, metalness: 0.75, roughness: 0.26 }))
      const ring: THREE.Vector3[] = []
      for (let i = 0; i <= 48; i++) {
        const angle = (i / 48) * Math.PI * 2
        const x = ex + Math.cos(angle) * 0.163
        const y = ey + Math.sin(angle) * 0.162
        ring.push(new three.Vector3(x, y, shell.front(x, y) + 0.074))
      }
      const ringCurve = new three.CatmullRomCurve3(ring, true)
      content.add(new three.Mesh(this.ownGeometry(new three.TubeGeometry(ringCurve, 64, 0.018, 10, true)), frame))
      const glass = new three.Mesh(
        assets.disc,
        this.own(new three.MeshBasicMaterial({ color: 0xffffff, transparent: true, opacity: 0.1, depthWrite: false })),
      )
      glass.position.set(ex, ey, shell.front(ex, ey) + 0.068)
      glass.scale.setScalar(0.152)
      content.add(glass)

      const hinge = new three.Group()
      const hx = ex + 0.14
      const hy = ey - 0.081
      hinge.position.set(hx, hy, shell.front(hx, hy) + 0.06)
      const chain: THREE.Vector3[] = []
      for (let i = 0; i <= 12; i++) {
        const v = i / 12
        chain.push(new three.Vector3(Math.sin(v * Math.PI * 0.77) * 0.08, -v * 0.27, (1 - v) * 0.02 - v * 0.03))
      }
      hinge.add(this.stroke(chain, 0.009, frame, assets))
      const charm = new three.Mesh(assets.sphere, frame)
      charm.position.copy(chain[chain.length - 1])
      charm.scale.setScalar(0.017)
      hinge.add(charm)
      content.add(hinge)
      this.swingers.push({ object: hinge, axis: 'z', spring: new Spring(0, 40, 4), gain: 1.4 })
    }

    if (this.spec.accessory === 'sprout') {
      const leafMaterial = this.own(
        new three.MeshPhysicalMaterial({
          color: 0x7fd88f,
          roughness: 0.45,
          sheen: 0.6,
          sheenColor: new three.Color(0xd9ffd9),
          clearcoat: 0.3,
        }),
      )
      const baseX = 0.06
      const sprout = new three.Group()
      sprout.position.set(baseX, shell.topAt(baseX) - 0.035, 0.04)
      const stem: THREE.Vector3[] = []
      for (let i = 0; i <= 8; i++) {
        const v = i / 8
        stem.push(new three.Vector3(Math.sin(v * 1.6) * 0.035, v * 0.2, 0))
      }
      sprout.add(this.stroke(stem, 0.016, leafMaterial, assets))
      const tip = stem[stem.length - 1]
      for (const side of [-1, 1]) {
        const leaf = new three.Mesh(assets.sphere, leafMaterial)
        leaf.position.set(tip.x + side * 0.085, tip.y + 0.03, 0)
        leaf.rotation.z = side * -0.55
        leaf.scale.set(0.105, 0.045, 0.06)
        sprout.add(leaf)
      }
      content.add(sprout)
      this.topExtent = Math.max(this.topExtent, sprout.position.y + 0.26)
      this.swingers.push({ object: sprout, axis: 'z', spring: new Spring(0, 50, 5), gain: 1.1 })
    }

    if (this.spec.accessory === 'bowtie') {
      const satin = this.own(
        new three.MeshPhysicalMaterial({
          color: 0x2a1626,
          roughness: 0.5,
          sheen: 1,
          sheenRoughness: 0.4,
          sheenColor: new three.Color(0x9a7895),
        }),
      )
      const by = this.bounds.minY + 0.13
      const bow = new three.Group()
      bow.position.set(0, by, shell.front(0, by + 0.04) + 0.03)
      // Fabric knot: a soft rounded square, not a bead.
      const knotShape = new three.Shape()
      const kw = 0.052
      const kh = 0.062
      const kr = 0.03
      knotShape.moveTo(-kw + kr, -kh)
      knotShape.lineTo(kw - kr, -kh)
      knotShape.quadraticCurveTo(kw, -kh, kw, -kh + kr)
      knotShape.lineTo(kw, kh - kr)
      knotShape.quadraticCurveTo(kw, kh, kw - kr, kh)
      knotShape.lineTo(-kw + kr, kh)
      knotShape.quadraticCurveTo(-kw, kh, -kw, kh - kr)
      knotShape.lineTo(-kw, -kh + kr)
      knotShape.quadraticCurveTo(-kw, -kh, -kw + kr, -kh)
      const knotGeometry = this.ownGeometry(
        new three.ExtrudeGeometry(knotShape, {
          depth: 0.03,
          bevelEnabled: true,
          bevelThickness: 0.032,
          bevelSize: 0.022,
          bevelSegments: 6,
          curveSegments: 12,
        }),
      )
      knotGeometry.translate(0, 0, 0.004)
      bow.add(new three.Mesh(knotGeometry, satin))
      // Each wing is a soft extruded bow shape that widens toward its outer edge.
      const wingShape = new three.Shape()
      wingShape.moveTo(0, 0.038)
      wingShape.bezierCurveTo(0.07, 0.07, 0.15, 0.13, 0.2, 0.12)
      wingShape.bezierCurveTo(0.255, 0.11, 0.262, -0.11, 0.2, -0.12)
      wingShape.bezierCurveTo(0.15, -0.13, 0.07, -0.07, 0, -0.038)
      wingShape.bezierCurveTo(0.012, -0.012, 0.012, 0.012, 0, 0.038)
      const wingGeometry = this.ownGeometry(
        new three.ExtrudeGeometry(wingShape, {
          depth: 0.03,
          bevelEnabled: true,
          bevelThickness: 0.05,
          bevelSize: 0.03,
          bevelSegments: 6,
          curveSegments: 20,
        }),
      )
      wingGeometry.translate(0, 0, -0.01)
      for (const side of [-1, 1]) {
        const wing = new three.Mesh(wingGeometry, satin)
        wing.position.set(side * 0.03, 0, -0.01)
        wing.scale.set(side, 1, 1)
        bow.add(wing)
      }
      content.add(bow)
      this.swingers.push({ object: bow, axis: 'z', spring: new Spring(0, 70, 6), gain: 0.35 })
    }

    if (this.spec.accessory === 'bunny-ears') {
      const inner = this.own(
        new three.MeshPhysicalMaterial({
          color: 0xffa9c2,
          roughness: 0.5,
          sheen: 0.4,
          sheenColor: new three.Color(0xffe0ea),
        }),
      )
      for (const side of [-1, 1]) {
        const baseX = side * 0.3
        const pivot = new three.Group()
        pivot.position.set(baseX, shell.topAt(baseX) - 0.12, 0.02)
        const ear = this.bodyPart(
          assets,
          this.skin,
          new three.Vector3(0, 0.3, 0),
          new three.Vector3(0.14, 0.36, 0.11),
          0,
          pivot.position.y,
          0.72,
        )
        const lining = new three.Mesh(assets.sphere, inner)
        lining.position.set(0, 0.33, 0.082)
        lining.scale.set(0.075, 0.24, 0.03)
        pivot.add(ear, lining)
        content.add(pivot)
        this.ears.push({ pivot, side, spring: new Spring(0, 180, 7) })
        this.topExtent = Math.max(this.topExtent, pivot.position.y + 0.64)
      }
    }
  }

  private buildFx(assets: ClaySharedAssets): void {
    const three = this.three
    const { maxX, minY } = this.bounds
    const maxY = this.topExtent
    const glow = new three.Color(this.spec.colors.glow)

    const sprite = (texture: THREE.Texture, color: THREE.ColorRepresentation): THREE.Sprite => {
      const material = this.own(
        new three.SpriteMaterial({ map: texture, color, transparent: true, depthWrite: false, toneMapped: false }),
      )
      return new three.Sprite(material)
    }
    const setOpacity = (object: THREE.Object3D, opacity: number): void => {
      const material = (object as THREE.Mesh | THREE.Sprite).material as THREE.Material
      material.opacity = opacity
    }

    // Thought dots rising toward the upper right.
    {
      const group = new three.Group()
      const dots: THREE.Mesh[] = []
      for (let i = 0; i < 3; i++) {
        const material = this.own(
          new three.MeshPhysicalMaterial({
            color: glow.clone().lerp(new three.Color(0xffffff), 0.55),
            roughness: 0.3,
            clearcoat: 1,
            transparent: true,
          }),
        )
        const dot = new three.Mesh(assets.sphere, material)
        dot.position.set(maxX * 0.38 + i * 0.16, maxY - 0.02 + i * 0.13, 0.25)
        dots.push(dot)
        group.add(dot)
      }
      this.scene.add(group)
      this.fx.set('think', {
        group,
        amount: new Spring(0, 90, 15),
        update: (time, amount) => {
          dots.forEach((dot, i) => {
            const pulse = 0.55 + 0.45 * Math.max(0, Math.sin(time * 3.2 - i * 0.9))
            dot.scale.setScalar((0.04 + i * 0.022) * pulse * amount)
            setOpacity(dot, amount)
          })
        },
      })
    }

    // Two sparks orbiting the body while working.
    {
      const group = new three.Group()
      const sparks: THREE.Mesh[] = []
      for (let i = 0; i < 2; i++) {
        const material = this.own(
          new three.MeshBasicMaterial({ color: glow.clone().lerp(new three.Color(0xffffff), 0.4), transparent: true, toneMapped: false }),
        )
        const spark = new three.Mesh(assets.sphere, material)
        sparks.push(spark)
        group.add(spark)
      }
      group.rotation.x = 0.32
      group.rotation.z = -0.12
      this.scene.add(group)
      const centerY = (maxY + minY) / 2
      this.fx.set('work', {
        group,
        amount: new Spring(0, 90, 15),
        update: (time, amount) => {
          sparks.forEach((spark, i) => {
            const angle = time * 2.6 + i * Math.PI
            spark.position.set(Math.cos(angle) * (maxX + 0.2), centerY + Math.sin(angle * 2) * 0.05, Math.sin(angle) * 0.5)
            spark.scale.setScalar(0.042 * amount * (0.8 + 0.2 * Math.sin(time * 9 + i)))
            setOpacity(spark, amount)
          })
        },
      })
    }

    // Sleeping "z" letters drifting up.
    {
      const group = new three.Group()
      const letters = [0, 1, 2].map(() => sprite(assets.glyphZ, glow.clone().lerp(new three.Color(0xffffff), 0.6)))
      letters.forEach((letter) => group.add(letter))
      this.scene.add(group)
      this.fx.set('zzz', {
        group,
        amount: new Spring(0, 60, 14),
        update: (time, amount) => {
          letters.forEach((letter, i) => {
            const cycle = (time * 0.32 + i / 3) % 1
            letter.position.set(maxX * 0.45 + cycle * 0.32 + Math.sin(cycle * 6 + i) * 0.04, maxY - 0.05 + cycle * 0.55, 0.3)
            letter.scale.setScalar((0.16 + cycle * 0.16) * amount)
            setOpacity(letter, amount * Math.sin(cycle * Math.PI))
          })
        },
      })
    }

    // Sparkles popping around the head when happy.
    {
      const group = new three.Group()
      const spots: Array<[number, number]> = [
        [-maxX * 0.95, maxY * 0.75],
        [maxX * 0.98, maxY * 0.85],
        [-maxX * 0.55, maxY + 0.18],
        [maxX * 0.5, maxY + 0.22],
        [maxX * 1.05, minY + 0.45],
      ]
      const sparkles = spots.map(() => sprite(assets.glyphSparkle, glow.clone().lerp(new three.Color(0xffffff), 0.35)))
      sparkles.forEach((sparkle, i) => {
        sparkle.position.set(spots[i][0], spots[i][1], 0.3)
        group.add(sparkle)
      })
      this.scene.add(group)
      this.fx.set('sparkle', {
        group,
        amount: new Spring(0, 90, 15),
        update: (time, amount) => {
          sparkles.forEach((sparkle, i) => {
            const cycle = (time * 0.9 + i * 0.37) % 1
            const pop = Math.sin(Math.min(1, cycle / 0.6) * Math.PI)
            sparkle.scale.setScalar(0.17 * pop * amount)
            sparkle.material.rotation = time * 1.4 + i
            setOpacity(sparkle, amount * pop)
          })
        },
      })
    }

    // Attention bubble above the head.
    {
      const group = new three.Group()
      const bubble = sprite(assets.glyphAlert, 0xffffff)
      group.add(bubble)
      this.scene.add(group)
      this.fx.set('alert', {
        group,
        amount: new Spring(0, 160, 14),
        update: (time, amount) => {
          bubble.position.set(maxX * 0.62, maxY + 0.16 + Math.sin(time * 5) * 0.025, 0.3)
          bubble.scale.setScalar(0.3 * amount * (1 + Math.max(0, Math.sin(time * 5)) * 0.06))
          setOpacity(bubble, amount)
        },
      })
    }
  }

  /** Tiny avatars drop the room reserved for effects so the body fills the frame. */
  setCompact(compact: boolean): void {
    if (compact === this.compactFrame) return
    this.compactFrame = compact
    this.frameCamera()
  }

  private frameCamera(): void {
    const { minX, maxX, minY } = this.bounds
    const maxY = this.topExtent
    const compact = this.compactFrame
    const top = maxY + (compact ? 0.05 : 0.36)
    const bottom = minY - (compact ? 0.08 : 0.16)
    const halfWidth = Math.max(Math.abs(minX), Math.abs(maxX)) + (compact ? 0.04 : 0.22)
    const halfHeight = (top - bottom) / 2
    const half = Math.max(halfWidth, halfHeight)
    const centerY = (top + bottom) / 2
    const distance = half / Math.tan((this.camera.fov * Math.PI) / 360)
    this.camera.position.set(0, centerY + distance * 0.07, distance)
    this.camera.lookAt(0, centerY, 0)
    this.camera.updateProjectionMatrix()
  }
}

function fxKindOf(fx: FxRig, all: Map<FxKind, FxRig>): FxKind {
  for (const [kind, candidate] of all) if (candidate === fx) return kind
  return 'none'
}

export function moodForSemanticState(state: string): ClayMood {
  switch (state) {
    case 'observing':
      return 'observing'
    case 'listening':
      return 'listening'
    case 'reflecting':
    case 'thinking':
      return 'thinking'
    case 'orchestrating':
    case 'working':
      return 'working'
    case 'speaking':
      return 'speaking'
    case 'celebrating':
    case 'happy':
      return 'happy'
    case 'paused':
    case 'sleeping':
      return 'sleeping'
    case 'needs_approval':
    case 'alert':
      return 'alert'
    default:
      return 'idle'
  }
}
