/**
 * One WebGL context for every clay avatar on screen.
 *
 * Browsers cap live WebGL contexts and the Pulse appears in many places at once (sidebar,
 * header, chat hero, toast, voice stage), so a single offscreen renderer draws each instance
 * into a scissored corner of its buffer and blits that corner into the instance's own 2D
 * canvas. three.js is loaded lazily on first use, like the other 3D surfaces of the app.
 */
import type * as THREE from 'three'
import { getClayCharacter, type ClayCharacterSpec } from './characters'
import { ClayRig, type ClayMood, type ClaySharedAssets } from './rig'
import { buildClayShell, type ClayShell } from './shell'

type Three = typeof import('three')

export interface ClayInstanceOptions {
  preset: string
  size: number
  mood: ClayMood
  animated: boolean
  followPointer: boolean
}

export interface ClayInstance {
  update(options: Partial<ClayInstanceOptions>): void
  setAudioLevel(level: number): void
  poke(): void
  dispose(): void
}

const MAX_PIXEL_RATIO = 2
/** Below this size effects are unreadable and a lower frame rate is invisible. */
const COMPACT_SIZE = 44
const COMPACT_FRAME_INTERVAL_MS = 1000 / 24

interface InstanceState extends ClayInstanceOptions {
  canvas: HTMLCanvasElement
  context: CanvasRenderingContext2D
  rig: ClayRig
  rigPreset: string
  visible: boolean
  dirty: boolean
  lastRender: number
  audio: number
}

function makeTexture(three: Three, draw: (ctx: CanvasRenderingContext2D, size: number) => void): THREE.Texture {
  const size = 128
  const canvas = document.createElement('canvas')
  canvas.width = size
  canvas.height = size
  const ctx = canvas.getContext('2d')
  if (ctx) draw(ctx, size)
  const texture = new three.CanvasTexture(canvas)
  texture.colorSpace = three.SRGBColorSpace
  return texture
}

function buildAssets(three: Three): ClaySharedAssets {
  const shells = new Map<string, { geometry: THREE.BufferGeometry; shell: ClayShell }>()
  const radial = makeTexture(three, (ctx, size) => {
    const gradient = ctx.createRadialGradient(size / 2, size / 2, 0, size / 2, size / 2, size / 2)
    gradient.addColorStop(0, 'rgba(255,255,255,1)')
    gradient.addColorStop(0.45, 'rgba(255,255,255,0.55)')
    gradient.addColorStop(1, 'rgba(255,255,255,0)')
    ctx.fillStyle = gradient
    ctx.fillRect(0, 0, size, size)
  })
  const glyphZ = makeTexture(three, (ctx, size) => {
    ctx.fillStyle = 'white'
    ctx.font = `800 ${size * 0.78}px "Segoe UI", system-ui, sans-serif`
    ctx.textAlign = 'center'
    ctx.textBaseline = 'middle'
    ctx.fillText('z', size / 2, size / 2 + size * 0.04)
  })
  const glyphAlert = makeTexture(three, (ctx, size) => {
    ctx.fillStyle = 'rgba(255, 196, 92, 1)'
    ctx.beginPath()
    ctx.arc(size / 2, size / 2, size * 0.44, 0, Math.PI * 2)
    ctx.fill()
    ctx.fillStyle = 'rgba(40, 22, 10, 1)'
    ctx.font = `900 ${size * 0.62}px "Segoe UI", system-ui, sans-serif`
    ctx.textAlign = 'center'
    ctx.textBaseline = 'middle'
    ctx.fillText('!', size / 2, size / 2 + size * 0.03)
  })
  const glyphSparkle = makeTexture(three, (ctx, size) => {
    const c = size / 2
    const glow = ctx.createRadialGradient(c, c, 0, c, c, c)
    glow.addColorStop(0, 'rgba(255,255,255,0.9)')
    glow.addColorStop(0.3, 'rgba(255,255,255,0.25)')
    glow.addColorStop(1, 'rgba(255,255,255,0)')
    ctx.fillStyle = glow
    ctx.fillRect(0, 0, size, size)
    ctx.fillStyle = 'white'
    ctx.beginPath()
    for (let i = 0; i < 8; i++) {
      const angle = (i / 8) * Math.PI * 2 - Math.PI / 2
      const radius = i % 2 === 0 ? c * 0.92 : c * 0.16
      ctx.lineTo(c + Math.cos(angle) * radius, c + Math.sin(angle) * radius)
    }
    ctx.closePath()
    ctx.fill()
  })

  return {
    sphere: new three.SphereGeometry(1, 28, 18),
    disc: new three.CircleGeometry(1, 40),
    radial,
    glyphZ,
    glyphAlert,
    glyphSparkle,
    shellGeometry(spec: ClayCharacterSpec) {
      const cached = shells.get(spec.id)
      if (cached) return cached
      const shell = buildClayShell(spec, { rows: 56, samplesPerPoint: 5 })
      const geometry = new three.BufferGeometry()
      geometry.setAttribute('position', new three.BufferAttribute(shell.positions, 3))
      geometry.setAttribute('normal', new three.BufferAttribute(shell.normals, 3))
      const top = new three.Color(spec.colors.top)
      const bottom = new three.Color(spec.colors.bottom)
      const colors = new Float32Array(shell.heights.length * 3)
      const mixed = new three.Color()
      for (let i = 0; i < shell.heights.length; i++) {
        const h = shell.heights[i]
        const t = h * h * (3 - 2 * h)
        mixed.copy(bottom).lerp(top, t)
        colors[i * 3] = mixed.r
        colors[i * 3 + 1] = mixed.g
        colors[i * 3 + 2] = mixed.b
      }
      geometry.setAttribute('color', new three.BufferAttribute(colors, 3))
      geometry.setIndex(new three.BufferAttribute(shell.indices, 1))
      geometry.computeBoundingSphere()
      const entry = { geometry, shell }
      shells.set(spec.id, entry)
      return entry
    },
  }
}

export class ClayStage {
  private readonly instances = new Set<InstanceState>()
  private readonly observer: IntersectionObserver | null
  private bufferSize = 0
  private frame = 0
  private lastTime = 0
  private lost = false
  private pointer = { x: 0, y: 0, at: -Infinity }

  private constructor(
    private readonly three: Three,
    private readonly renderer: THREE.WebGLRenderer,
    private readonly assets: ClaySharedAssets,
    private readonly environment: THREE.Texture,
  ) {
    this.observer =
      typeof IntersectionObserver === 'function'
        ? new IntersectionObserver((entries) => {
            for (const entry of entries) {
              for (const instance of this.instances) {
                if (instance.canvas === entry.target) {
                  instance.visible = entry.isIntersecting
                  if (instance.visible) instance.dirty = true
                }
              }
            }
            this.schedule()
          })
        : null
    window.addEventListener(
      'pointermove',
      (event) => {
        this.pointer = { x: event.clientX, y: event.clientY, at: performance.now() }
      },
      { passive: true },
    )
    document.addEventListener('visibilitychange', () => this.schedule())
    renderer.domElement.addEventListener('webglcontextlost', (event) => {
      event.preventDefault()
      this.lost = true
    })
    renderer.domElement.addEventListener('webglcontextrestored', () => {
      this.lost = false
      for (const instance of this.instances) instance.dirty = true
      this.schedule()
    })
  }

  static async create(three: Three): Promise<ClayStage | null> {
    let renderer: THREE.WebGLRenderer
    try {
      renderer = new three.WebGLRenderer({
        alpha: true,
        antialias: true,
        premultipliedAlpha: true,
        powerPreference: 'low-power',
      })
    } catch {
      return null
    }
    renderer.setPixelRatio(1)
    renderer.setClearColor(0x000000, 0)
    // Khronos PBR Neutral keeps the candy colors saturated (ACES washes bright pastels out).
    renderer.toneMapping = three.NeutralToneMapping
    renderer.toneMappingExposure = 0.88
    renderer.outputColorSpace = three.SRGBColorSpace
    const { RoomEnvironment } = await import('three/examples/jsm/environments/RoomEnvironment.js')
    const pmrem = new three.PMREMGenerator(renderer)
    const environment = pmrem.fromScene(new RoomEnvironment(), 0.04).texture
    pmrem.dispose()
    return new ClayStage(three, renderer, buildAssets(three), environment)
  }

  mount(canvas: HTMLCanvasElement, options: ClayInstanceOptions): ClayInstance {
    const context = canvas.getContext('2d')
    if (!context) throw new Error('2d canvas unavailable')
    const state: InstanceState = {
      ...options,
      canvas,
      context,
      rig: this.createRig(options.preset),
      rigPreset: options.preset,
      visible: this.observer === null,
      dirty: true,
      lastRender: -Infinity,
      audio: 0,
    }
    state.rig.setMood(options.mood)
    this.instances.add(state)
    this.observer?.observe(canvas)
    this.schedule()

    return {
      update: (next) => {
        Object.assign(state, next)
        if (state.preset !== state.rigPreset) {
          state.rig.dispose()
          state.rig = this.createRig(state.preset)
          state.rigPreset = state.preset
        }
        state.rig.setMood(state.mood)
        state.dirty = true
        this.schedule()
      },
      setAudioLevel: (level) => {
        state.audio = level
        state.rig.setAudioLevel(level)
      },
      poke: () => {
        state.rig.poke()
        state.dirty = true
        this.schedule()
      },
      dispose: () => {
        this.observer?.unobserve(canvas)
        this.instances.delete(state)
        state.rig.dispose()
      },
    }
  }

  private createRig(preset: string): ClayRig {
    const rig = new ClayRig(this.three, getClayCharacter(preset), this.assets)
    rig.scene.environment = this.environment
    return rig
  }

  private schedule(): void {
    if (this.frame || typeof window === 'undefined') return
    this.frame = window.requestAnimationFrame(this.tick)
  }

  private readonly tick = (now: number): void => {
    this.frame = 0
    const dt = this.lastTime ? Math.min(0.1, (now - this.lastTime) / 1000) : 1 / 60
    this.lastTime = now
    const inactive =
      document.hidden || document.documentElement.dataset.windowActive === 'false' || this.lost
    let keepRunning = false
    if (!inactive) {
      for (const instance of this.instances) {
        if (!instance.visible || !instance.canvas.isConnected) continue
        const compact = instance.size < COMPACT_SIZE
        if (instance.animated) {
          keepRunning = true
          if (compact && now - instance.lastRender < COMPACT_FRAME_INTERVAL_MS) continue
          const elapsed = instance.lastRender === -Infinity ? dt : Math.min(0.1, (now - instance.lastRender) / 1000)
          this.applyPointer(instance)
          instance.rig.update(elapsed, { animated: true, compact })
          this.draw(instance, now)
        } else if (instance.dirty) {
          instance.rig.update(0, { animated: false, compact })
          this.draw(instance, now)
        }
      }
    }
    if (keepRunning && !inactive) this.schedule()
  }

  private applyPointer(instance: InstanceState): void {
    if (!instance.followPointer) {
      instance.rig.setPointer(0, 0, 0)
      return
    }
    const age = performance.now() - this.pointer.at
    const strength = age < 2500 ? 1 : Math.max(0, 1 - (age - 2500) / 2500)
    if (strength <= 0) {
      instance.rig.setPointer(0, 0, 0)
      return
    }
    const rect = instance.canvas.getBoundingClientRect()
    const cx = rect.left + rect.width / 2
    const cy = rect.top + rect.height / 2
    const reach = Math.max(260, rect.width * 4)
    instance.rig.setPointer((this.pointer.x - cx) / reach, (this.pointer.y - cy) / reach, strength)
  }

  private draw(instance: InstanceState, now: number): void {
    const ratio = Math.min(window.devicePixelRatio || 1, MAX_PIXEL_RATIO)
    const px = Math.max(8, Math.round(instance.size * ratio))
    if (instance.canvas.width !== px || instance.canvas.height !== px) {
      instance.canvas.width = px
      instance.canvas.height = px
    }
    // Supersample, then let the 2D blit downscale: smoother silhouettes and crisper eyes.
    const target = Math.round(px * (px <= 400 ? 1.5 : 1.25))
    if (target > this.bufferSize) {
      this.bufferSize = Math.min(1024, Math.max(target, 256))
      this.renderer.setSize(this.bufferSize, this.bufferSize, false)
    }
    const drawn = Math.min(target, this.bufferSize)
    this.renderer.setViewport(0, 0, drawn, drawn)
    this.renderer.setScissor(0, 0, drawn, drawn)
    this.renderer.setScissorTest(true)
    this.renderer.render(instance.rig.scene, instance.rig.camera)
    instance.context.clearRect(0, 0, px, px)
    instance.context.imageSmoothingQuality = 'high'
    instance.context.drawImage(this.renderer.domElement, 0, this.bufferSize - drawn, drawn, drawn, 0, 0, px, px)
    instance.lastRender = now
    instance.dirty = false
  }
}

let stagePromise: Promise<ClayStage | null> | null = null

/** Resolves to the shared stage, or null when WebGL is unavailable (tests, old GPUs). */
export function loadClayStage(): Promise<ClayStage | null> {
  if (!stagePromise) {
    if (typeof window === 'undefined' || typeof window.WebGLRenderingContext === 'undefined') {
      stagePromise = Promise.resolve(null)
      return stagePromise
    }
    stagePromise = import('three')
      .then((three) => ClayStage.create(three))
      .catch(() => null)
  }
  return stagePromise
}
