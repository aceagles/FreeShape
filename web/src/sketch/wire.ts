/** A point in the sketch plane: [u, v] in mm along the plane's x and y directions. */
export type Uv = readonly [number, number]
export type Vec3 = readonly [number, number, number]

/** Solve status of a point or entity, as the server's `status_of` gives it. */
export type Status = 'free' | 'defined' | 'conflicting'

/** An entity of the freeshape.sketch format. `construction` entities are drawn dashed and make no region. */
export interface SketchEntity {
  type: string
  construction?: boolean
  /** line: ends; arc: start and end (counter-clockwise from p1 to p2 about c) */
  p1?: string
  p2?: string
  /** circle, arc, ellipse: centre point */
  c?: string
  r?: number
  /** point, text: its point */
  p?: string
  /** text: the text, its height in mm, the font family, bold, italic and the angle in degrees (the corner is `p`). */
  text?: string
  size?: number
  font?: string
  bold?: boolean
  italic?: boolean
  angle?: number
  /** ellipse: end of the major axis */
  a?: string
  /** spline: the points it passes through */
  pts?: string[]
  closed?: boolean
  helper?: boolean
}

export interface SketchConstraint {
  id: string
  type: string
  refs: string[]
  value?: number
  /** A dimension: where its label sits (sketch coordinates), and where the measured geometry was when it was put there. */
  pos?: Uv
  pos_anchor?: Uv
  /** A dimension made from an expression: the text as typed ("#w*2"); `value` is what it evaluates to. */
  expr?: string
}

export interface SketchData {
  points: Record<string, Uv>
  entities: Record<string, SketchEntity>
  constraints: SketchConstraint[]
}

export interface SketchStatus {
  ok: boolean
  dof: number
  entities: Record<string, Status>
  points: Record<string, Status>
  constraints: Record<string, 'ok' | 'conflicting'>
}

/** The sketch plane's frame in world coordinates (the engine's sketch_frame). */
export interface Frame {
  origin: Vec3
  xdir: Vec3
  ydir: Vec3
  normal: Vec3
}

export interface FrameEdge {
  pick: unknown
  points: Uv[]
  height: number
  /** Each point's distance from the plane along its normal (mm, signed), in step with `points`; absent when the server sent none. */
  heights?: number[]
}

/** What `sketch.opened` and `sketch.state` carry, and what `sketch.changed` carries without the frame. */
export interface SketchView {
  document: string
  tab: string
  feature: string | null
  name: string
  plane: unknown
  sketch: SketchData
  status: SketchStatus
  canUndo: boolean
  canRedo: boolean
  /** The outlines of each text of the sketch, as the server draws them (I3.8): text id to its loops in sketch coordinates. Absent when the sketch holds no text. */
  outlines: Record<string, Uv[][]>
  frame: Frame
  edges: FrameEdge[]
  /** The tab revision the frame and the edges were read at: `sketch.use_edge` sends it back with a pick. */
  revision: number | null
}

const isObj = (v: unknown): v is Record<string, unknown> => typeof v === 'object' && v !== null && !Array.isArray(v)
const isNum = (v: unknown): v is number => typeof v === 'number' && Number.isFinite(v)
const isUv = (v: unknown): v is Uv => Array.isArray(v) && v.length === 2 && isNum(v[0]) && isNum(v[1])
const isVec3 = (v: unknown): v is Vec3 => Array.isArray(v) && v.length === 3 && v.every(isNum)

export function parseSketchData(raw: unknown): SketchData | null {
  if (!isObj(raw) || !isObj(raw['points']) || !isObj(raw['entities']) || !Array.isArray(raw['constraints'])) return null
  const points: Record<string, Uv> = {}
  for (const [id, p] of Object.entries(raw['points'])) if (isUv(p)) points[id] = p
  const entities: Record<string, SketchEntity> = {}
  for (const [id, e] of Object.entries(raw['entities'])) if (isObj(e) && typeof e['type'] === 'string') entities[id] = e as unknown as SketchEntity
  const constraints: SketchConstraint[] = []
  for (const c of raw['constraints'])
    if (isObj(c) && typeof c['id'] === 'string' && typeof c['type'] === 'string' && Array.isArray(c['refs']))
      constraints.push({ id: c['id'], type: c['type'], refs: c['refs'].filter((r): r is string => typeof r === 'string'), ...(isNum(c['value']) ? { value: c['value'] } : {}),
        ...(typeof c['expr'] === 'string' && c['expr'].trim() !== '' ? { expr: c['expr'] } : {}),
        ...(isUv(c['pos']) ? { pos: c['pos'] } : {}),
        ...(isUv(c['pos_anchor']) ? { pos_anchor: c['pos_anchor'] } : {}),
      })
  return { points, entities, constraints }
}

/** The `outlines` of a sketch message: each text's loops of [u, v] points, as far as they are well formed. */
export function parseOutlines(raw: unknown): Record<string, Uv[][]> {
  const out: Record<string, Uv[][]> = {}
  if (!isObj(raw)) return out
  for (const [id, loops] of Object.entries(raw)) {
    if (!Array.isArray(loops)) continue
    out[id] = loops.filter((l): l is unknown[] => Array.isArray(l)).map((l) => l.filter(isUv))
  }
  return out
}

export function parseSketchStatus(raw: unknown): SketchStatus | null {
  if (!isObj(raw) || !isObj(raw['entities']) || !isObj(raw['points']) || !isObj(raw['constraints'])) return null
  return {
    ok: raw['ok'] !== false,
    dof: isNum(raw['dof']) ? raw['dof'] : 0,
    entities: raw['entities'] as Record<string, Status>,
    points: raw['points'] as Record<string, Status>,
    constraints: raw['constraints'] as Record<string, 'ok' | 'conflicting'>,
  }
}

export function parseFrame(raw: unknown): Frame | null {
  if (!isObj(raw) || !isVec3(raw['origin']) || !isVec3(raw['xdir']) || !isVec3(raw['ydir']) || !isVec3(raw['normal'])) return null
  return { origin: raw['origin'], xdir: raw['xdir'], ydir: raw['ydir'], normal: raw['normal'] }
}

/** What depends on the model under the sketch: the plane's frame, the model edges a pick names, and the tab revision both were read at. */
export interface SketchFrame {
  frame: Frame
  edges: FrameEdge[]
  revision: number | null
}

const parseEdges = (raw: unknown[]): FrameEdge[] =>
  raw.filter(isObj).map((e) => {
    const points = Array.isArray(e['points']) ? e['points'].filter(isUv) : []
    const heights = e['heights']
    // heights that do not match the points one for one are dropped: the edge is then taken where it lands on the plane
    const lifted = Array.isArray(heights) && heights.length === points.length && heights.every(isNum) && Array.isArray(e['points']) && e['points'].length === points.length
    return { pick: e['pick'], points, height: isNum(e['height']) ? e['height'] : 0, ...(lifted ? { heights: heights as number[] } : {}) }
  })

/**
 * A `sketch.frame` message (FS-78): the server sends it when the tab under the open sketch was rebuilt, with the frame and the
 * edges as the model has them now. Null when a field is missing or of the wrong shape.
 */
export function parseSketchFrame(m: unknown): (SketchFrame & { document: string; tab: string }) | null {
  if (!isObj(m) || typeof m['document'] !== 'string' || typeof m['tab'] !== 'string' || !Array.isArray(m['edges'])) return null
  const frame = parseFrame(m['frame'])
  if (!frame) return null
  return { document: m['document'], tab: m['tab'], frame, edges: parseEdges(m['edges']), revision: isNum(m['revision']) ? m['revision'] : null }
}

/**
 * The fields of a `sketch.opened` or `sketch.state` message as a SketchView, or null when one is missing or of the wrong
 * shape. A `sketch.changed` has no frame, edges or revision: pass the ones the sketch has as `keep`.
 */
export function parseSketchView(m: unknown, keep?: SketchFrame): SketchView | null {
  if (!isObj(m) || typeof m['document'] !== 'string' || typeof m['tab'] !== 'string') return null
  const sketch = parseSketchData(m['sketch'])
  const status = parseSketchStatus(m['status'])
  const frame = m['frame'] === undefined ? (keep?.frame ?? null) : parseFrame(m['frame'])
  if (!sketch || !status || !frame) return null
  const edges: FrameEdge[] = Array.isArray(m['edges']) ? parseEdges(m['edges']) : (keep?.edges ?? [])
  return {
    document: m['document'],
    tab: m['tab'],
    feature: typeof m['feature'] === 'string' ? m['feature'] : null,
    name: typeof m['name'] === 'string' ? m['name'] : 'Sketch',
    plane: m['plane'] ?? null,
    sketch,
    status,
    canUndo: m['can_undo'] === true,
    canRedo: m['can_redo'] === true,
    outlines: parseOutlines(m['outlines']),
    frame,
    edges,
    revision: isNum(m['revision']) ? m['revision'] : (keep?.revision ?? null),
  }
}
