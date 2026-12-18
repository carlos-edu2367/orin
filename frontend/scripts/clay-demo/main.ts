// Dev-only gallery for tuning the clay mascots: `npx vite --port 4180`, then open
// /scripts/clay-demo/index.html. Not part of the app build.
import { CLAY_CHARACTER_IDS } from '../../src/components/PulseAvatar/clay/characters'
import type { ClayMood } from '../../src/components/PulseAvatar/clay/rig'
import { loadClayStage, type ClayInstance } from '../../src/components/PulseAvatar/clay/stage'

const MOODS: Array<[ClayMood, string]> = [
  ['idle', 'Parado'],
  ['observing', 'Observando'],
  ['listening', 'Ouvindo'],
  ['thinking', 'Pensando'],
  ['working', 'Trabalhando'],
  ['speaking', 'Falando'],
  ['happy', 'Feliz'],
  ['alert', 'Alerta'],
  ['sleeping', 'Dormindo'],
]

const NAMES: Record<string, string> = {
  cloud: 'Nuvem',
  star: 'Estrela',
  drop: 'Gotinha',
  heart: 'Coração',
  frog: 'Sapinho',
  pebble: 'Seixo',
  flame: 'Brasa',
  bunny: 'Mochi',
}

async function main(): Promise<void> {
  const stage = await loadClayStage()
  if (!stage) {
    document.body.append('WebGL indisponível neste navegador.')
    return
  }
  const params = new URLSearchParams(location.search)
  let mood = (params.get('mood') as ClayMood | null) ?? 'idle'
  const instances: Array<{ instance: ClayInstance; canvas: HTMLCanvasElement }> = []

  const grid = document.querySelector('#grid') as HTMLElement
  for (const id of CLAY_CHARACTER_IDS) {
    const card = document.createElement('div')
    card.className = 'card'
    const canvas = document.createElement('canvas')
    const label = document.createElement('span')
    label.textContent = NAMES[id] ?? id
    card.append(canvas, label)
    grid.append(card)
    const instance = stage.mount(canvas, {
      preset: id,
      size: canvas.getBoundingClientRect().width || 240,
      mood,
      animated: true,
      followPointer: true,
    })
    canvas.addEventListener('click', () => instance.poke())
    instances.push({ instance, canvas })
  }

  const sizes = document.querySelector('#sizes') as HTMLElement
  for (const size of [22, 28, 48, 72, 164]) {
    const wrap = document.createElement('div')
    const canvas = document.createElement('canvas')
    canvas.style.width = `${size}px`
    canvas.style.height = `${size}px`
    wrap.append(canvas, document.createElement('br'), `${size}px`)
    sizes.append(wrap)
    const instance = stage.mount(canvas, { preset: 'cloud', size, mood, animated: true, followPointer: size >= 44 })
    instances.push({ instance, canvas })
  }

  const moodBar = document.querySelector('#moods') as HTMLElement
  const buttons = MOODS.map(([id, text]) => {
    const button = document.createElement('button')
    button.type = 'button'
    button.textContent = text
    button.setAttribute('aria-pressed', String(id === mood))
    button.addEventListener('click', () => {
      mood = id
      for (const b of buttons) b.setAttribute('aria-pressed', String(b === button))
      for (const { instance } of instances) instance.update({ mood })
    })
    moodBar.append(button)
    return button
  })

  const audio = document.querySelector('#audio') as HTMLInputElement
  audio.addEventListener('input', () => {
    for (const { instance } of instances) instance.setAudioLevel(Number(audio.value) / 100)
  })
  const reduced = document.querySelector('#reduced') as HTMLInputElement
  reduced.addEventListener('change', () => {
    for (const { instance } of instances) instance.update({ animated: !reduced.checked })
  })

  new ResizeObserver(() => {
    for (const { instance, canvas } of instances) {
      const width = canvas.getBoundingClientRect().width
      if (width > 0) instance.update({ size: width })
    }
  }).observe(grid)
}

void main()
