/**
 * Pure geometry for the clay characters (no three.js, no DOM): inflates a 2D silhouette
 * into a closed soft shell and answers "where is the front surface at (x, y)" so the face
 * can be glued onto the body.
 *
 * The body is an ellipsoid whose rim is pulled out to the silhouette: near the equator the
 * surface follows the contour, near the face it stays a smooth dome. Normals are analytic so
 * the seam at u = 0/1 shades without a visible line.
 */
import type { ClayCharacterSpec } from './characters'

const RIM_EXPONENT = 16

interface OutlineSample {
  x: number
  y: number
  dx: number
  dy: number
  baseX: number
  baseY: number
  baseDX: number
  baseDY: number
}

export interface ClayShell {
  positions: Float32Array
  normals: Float32Array
  /** 0 at the lowest point of the body, 1 at the highest (drives the color gradient). */
  heights: Float32Array
  indices: Uint32Array
  bounds: { minX: number; maxX: number; minY: number; maxY: number }
  /** z of the front surface at (x, y) in body space. */
  front: (x: number, y: number) => number
  /** Unit normal of the front surface at (x, y). */
  frontNormal: (x: number, y: number) => [number, number, number]
  /** Highest silhouette point near the given x (for things that sit on top). */
  topAt: (x: number) => number
}

function normalize3(x: number, y: number, z: number): [number, number, number] {
  const length = Math.hypot(x, y, z) || 1
  return [x / length, y / length, z / length]
}

function sampleOutline(spec: ClayCharacterSpec, samplesPerPoint: number): OutlineSample[] {
  const { contour, centerY, rx, ry } = spec
  const outline: OutlineSample[] = []
  const count = contour.length
  for (let i = 0; i < count; i++) {
    const a = contour[(i + count - 1) % count]
    const b = contour[i]
    const c = contour[(i + 1) % count]
    const d = contour[(i + 2) % count]
    for (let sample = 0; sample < samplesPerPoint; sample++) {
      const t = sample / samplesPerPoint
      const point = [0, 0]
      const tangent = [0, 0]
      for (let axis = 0; axis < 2; axis++) {
        const start = (c[axis] - a[axis]) * 0.45
        const end = (d[axis] - b[axis]) * 0.45
        const delta = c[axis] - b[axis]
        const quadratic = 3 * delta - 2 * start - end
        const cubic = start + end - 2 * delta
        point[axis] = b[axis] + t * (start + t * (quadratic + t * cubic))
        tangent[axis] = start + t * (2 * quadratic + 3 * t * cubic)
      }
      const x = point[0]
      const y = point[1] - centerY
      const [dx, dy] = tangent
      const ellipse = Math.hypot(x / rx, y / ry)
      const slope = (x * dx / (rx * rx) + y * dy / (ry * ry)) / ellipse
      outline.push({
        x,
        y,
        dx,
        dy,
        baseX: x / ellipse,
        baseY: y / ellipse,
        baseDX: (dx - (x * slope) / ellipse) / ellipse,
        baseDY: (dy - (y * slope) / ellipse) / ellipse,
      })
    }
  }
  return outline
}

/**
 * Replace the analytic normals with area-weighted normals of the real triangles. The analytic
 * blend between the face dome and the silhouette rim brightened a ring where the rim weight
 * ramps up; geometric normals shade the surface that is actually there. The u seam (first and
 * last column) and the two poles share positions, so their normals are averaged to stay smooth.
 */
function smoothGeometricNormals(
  positions: Float32Array,
  normals: Float32Array,
  indices: Uint32Array,
  rows: number,
  columns: number,
): void {
  const accum = new Float64Array(normals.length)
  for (let i = 0; i < indices.length; i += 3) {
    const a = indices[i] * 3
    const b = indices[i + 1] * 3
    const c = indices[i + 2] * 3
    const abx = positions[b] - positions[a]
    const aby = positions[b + 1] - positions[a + 1]
    const abz = positions[b + 2] - positions[a + 2]
    const acx = positions[c] - positions[a]
    const acy = positions[c + 1] - positions[a + 1]
    const acz = positions[c + 2] - positions[a + 2]
    const nx = aby * acz - abz * acy
    const ny = abz * acx - abx * acz
    const nz = abx * acy - aby * acx
    for (const v of [a, b, c]) {
      accum[v] += nx
      accum[v + 1] += ny
      accum[v + 2] += nz
    }
  }
  const stride = columns + 1
  const merge = (vertices: number[]): void => {
    let x = 0
    let y = 0
    let z = 0
    for (const v of vertices) {
      x += accum[v * 3]
      y += accum[v * 3 + 1]
      z += accum[v * 3 + 2]
    }
    for (const v of vertices) {
      accum[v * 3] = x
      accum[v * 3 + 1] = y
      accum[v * 3 + 2] = z
    }
  }
  for (let row = 0; row <= rows; row++) merge([row * stride, row * stride + columns])
  merge(Array.from({ length: stride }, (_, column) => column))
  merge(Array.from({ length: stride }, (_, column) => rows * stride + column))

  // Keep the analytic direction where the triangles degenerate (poles); flip if the winding
  // disagrees with it, so the result never points inward.
  for (let v = 0; v < normals.length; v += 3) {
    const length = Math.hypot(accum[v], accum[v + 1], accum[v + 2])
    if (length < 1e-12) continue
    let x = accum[v] / length
    let y = accum[v + 1] / length
    let z = accum[v + 2] / length
    if (x * normals[v] + y * normals[v + 1] + z * normals[v + 2] < 0) {
      x = -x
      y = -y
      z = -z
    }
    normals[v] = x
    normals[v + 1] = y
    normals[v + 2] = z
  }
}

export function buildClayShell(
  spec: ClayCharacterSpec,
  options: { rows?: number; samplesPerPoint?: number } = {},
): ClayShell {
  const rows = options.rows ?? 44
  const samplesPerPoint = options.samplesPerPoint ?? 4
  const { centerY, depth, rx, ry, edgeLight } = spec
  const outline = sampleOutline(spec, samplesPerPoint)
  const columns = outline.length

  const vertexCount = (rows + 1) * (columns + 1)
  const positions = new Float32Array(vertexCount * 3)
  const normals = new Float32Array(vertexCount * 3)
  const heights = new Float32Array(vertexCount)
  const indices = new Uint32Array(rows * columns * 6)

  let minX = Infinity
  let maxX = -Infinity
  let minY = Infinity
  let maxY = -Infinity
  let vertex = 0
  let index = 0
  for (let row = 0; row <= rows; row++) {
    const v = row / rows
    const radius = Math.sin(v * Math.PI)
    const elevation = Math.cos(v * Math.PI)
    const rimWeight = radius ** (RIM_EXPONENT - 1)
    const edge = radius * rimWeight
    const edgeSlope = RIM_EXPONENT * rimWeight
    for (let column = 0; column <= columns; column++) {
      const sample = outline[column % columns]
      const { x, y, dx, dy, baseX, baseY, baseDX, baseDY } = sample
      const tangentX = baseDX + (dx - baseDX) * rimWeight
      const tangentY = baseDY + (dy - baseDY) * rimWeight
      const radialX = baseX + (x - baseX) * edgeSlope
      const radialY = baseY + (y - baseY) * edgeSlope
      const edgeNormal = normalize3(
        -depth * radius * tangentY,
        depth * radius * tangentX,
        elevation * (tangentX * radialY - tangentY * radialX),
      )
      const faceNormal = normalize3((radius * baseX) / (rx * rx), (radius * baseY) / (ry * ry), elevation / depth)
      const blend = edgeLight * rimWeight
      const normal = normalize3(
        faceNormal[0] + (edgeNormal[0] - faceNormal[0]) * blend,
        faceNormal[1] + (edgeNormal[1] - faceNormal[1]) * blend,
        faceNormal[2] + (edgeNormal[2] - faceNormal[2]) * blend,
      )
      const px = baseX * radius + (x - baseX) * edge
      const py = centerY + baseY * radius + (y - baseY) * edge
      const pz = depth * elevation
      positions[vertex * 3] = px
      positions[vertex * 3 + 1] = py
      positions[vertex * 3 + 2] = pz
      normals[vertex * 3] = normal[0]
      normals[vertex * 3 + 1] = normal[1]
      normals[vertex * 3 + 2] = normal[2]
      if (px < minX) minX = px
      if (px > maxX) maxX = px
      if (py < minY) minY = py
      if (py > maxY) maxY = py
      if (row < rows && column < columns) {
        const a = row * (columns + 1) + column
        const b = a + columns + 1
        indices[index++] = a
        indices[index++] = b
        indices[index++] = a + 1
        indices[index++] = a + 1
        indices[index++] = b
        indices[index++] = b + 1
      }
      vertex++
    }
  }
  smoothGeometricNormals(positions, normals, indices, rows, columns)

  const span = Math.max(1e-6, maxY - minY)
  for (let i = 0; i < vertexCount; i++) heights[i] = (positions[i * 3 + 1] - minY) / span

  function front(x: number, y: number): number {
    const dy = y - centerY
    const normalizedRadius = Math.hypot(x / rx, dy / ry)
    if (normalizedRadius < 1e-5) return depth
    for (let i = 0; i < outline.length; i++) {
      const a = outline[i]
      const b = outline[(i + 1) % outline.length]
      const ex = b.x - a.x
      const ey = b.y - a.y
      const cross = x * ey - dy * ex
      if (Math.abs(cross) < 1e-5) continue
      const along = (a.x * dy - a.y * x) / cross
      const reach = (a.x * ey - a.y * ex) / cross
      if (along < 0 || along > 1 || reach <= 0) continue
      const edgeOffset = reach * normalizedRadius - 1
      let low = 0
      let high = 1
      for (let step = 0; step < 14; step++) {
        const r = (low + high) * 0.5
        if (r + edgeOffset * r ** RIM_EXPONENT < normalizedRadius) low = r
        else high = r
      }
      const r = (low + high) * 0.5
      return depth * Math.sqrt(Math.max(0, 1 - r * r))
    }
    return depth * Math.sqrt(Math.max(0, 1 - normalizedRadius * normalizedRadius))
  }

  function frontNormal(x: number, y: number): [number, number, number] {
    const e = 0.004
    return normalize3(front(x - e, y) - front(x + e, y), front(x, y - e) - front(x, y + e), 2 * e)
  }

  function topAt(x: number): number {
    let best = -Infinity
    for (const sample of outline) {
      if (Math.abs(sample.x - x) < 0.08 && sample.y + centerY > best) best = sample.y + centerY
    }
    return Number.isFinite(best) ? best : maxY
  }

  return { positions, normals, heights, indices, bounds: { minX, maxX, minY, maxY }, front, frontNormal, topAt }
}
