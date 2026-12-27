import type { SketchData, SketchEntity, Uv } from '../sketch/wire'

const PAD = 0.08

/** The box [u0, v0, u1, v1] around everything drawn, or null for an empty sketch. */
export function boundsOf(data: SketchData): [number, number, number, number] | null {
  let u0 = Infinity
  let v0 = Infinity
  let u1 = -Infinity
  let v1 = -Infinity
  const grow = (u: number, v: number, r = 0) => {
    u0 = Math.min(u0, u - r)
    v0 = Math.min(v0, v - r)
    u1 = Math.max(u1, u + r)
    v1 = Math.max(v1, v + r)
  }
  for (const [u, v] of Object.values(data.points)) grow(u, v)
  for (const e of Object.values(data.entities)) {
    const c = e.c === undefined ? undefined : data.points[e.c]
    if (c !== undefined && e.type === 'circle' && e.r !== undefined) grow(c[0], c[1], e.r)
  }
  return Number.isFinite(u0) ? [u0, v0, u1, v1] : null
}

/** One entity as an SVG path in sketch coordinates (v up: the group is flipped), or null when it cannot be drawn. */
export function pathOf(e: SketchEntity, pt: (id: string | undefined) => Uv | null): string | null {
  switch (e.type) {
    case 'line': {
      const a = pt(e.p1)
      const b = pt(e.p2)
      return a && b ? `M${a[0]} ${a[1]}L${b[0]} ${b[1]}` : null
    }
    case 'circle': {
      const c = pt(e.c)
      if (!c || e.r === undefined) return null
      return `M${c[0] - e.r} ${c[1]}a${e.r} ${e.r} 0 1 0 ${2 * e.r} 0a${e.r} ${e.r} 0 1 0 ${-2 * e.r} 0`
    }
    case 'arc': {
      const c = pt(e.c)
      const a = pt(e.p1)
      const b = pt(e.p2)
      if (!c || !a || !b) return null
      const r = Math.hypot(a[0] - c[0], a[1] - c[1])
      const a1 = Math.atan2(a[1] - c[1], a[0] - c[0])
      const a2 = Math.atan2(b[1] - c[1], b[0] - c[0])
      const sweep = (((a2 - a1) % (2 * Math.PI)) + 2 * Math.PI) % (2 * Math.PI)
      // counter-clockwise from p1 to p2; the group's flip turns SVG's sweep flag round
      return `M${a[0]} ${a[1]}A${r} ${r} 0 ${sweep > Math.PI ? 1 : 0} 1 ${b[0]} ${b[1]}`
    }
    case 'ellipse': {
      const c = pt(e.c)
      const a = pt(e.a)
      if (!c || !a || e.r === undefined) return null
      const rx = Math.hypot(a[0] - c[0], a[1] - c[1])
      const deg = (Math.atan2(a[1] - c[1], a[0] - c[0]) * 180) / Math.PI
      return `M${c[0] - rx} ${c[1]}A${rx} ${e.r} ${deg} 1 0 ${c[0] + rx} ${c[1]}A${rx} ${e.r} ${deg} 1 0 ${c[0] - rx} ${c[1]}`
    }
    case 'spline': {
      // the points it passes through, joined: close enough for a glance at what someone is drawing
      const ps = (e.pts ?? []).map(pt).filter((p): p is Uv => p !== null)
      if (ps.length < 2) return null
      return ps.map((p, i) => `${i === 0 ? 'M' : 'L'}${p[0]} ${p[1]}`).join('') + (e.closed ? 'Z' : '')
    }
    default:
      return null
  }
}

/** The holder's sketch, drawn read-only and flat: no picking, no tools, only what they have made so far. */
export function WatchDrawing({ data, ok }: { data: SketchData; ok: boolean }) {
  const box = boundsOf(data)
  if (box === null) return <p className="watch-empty">Nothing drawn yet.</p>
  const [u0, v0, u1, v1] = box
  const w = Math.max(u1 - u0, 1)
  const h = Math.max(v1 - v0, 1)
  const pad = Math.max(w, h) * PAD
  const pt = (id: string | undefined): Uv | null => (id === undefined ? null : (data.points[id] ?? null))
  const stroke = Math.max(w, h) / 200
  // v runs up on a sketch and down on the screen: the box is read from its far side and the group flipped
  return (
    <svg
      className="watch-drawing"
      data-testid="watch-drawing"
      data-ok={ok ? undefined : 'false'}
      viewBox={`${u0 - pad} ${-(v1 + pad)} ${w + 2 * pad} ${h + 2 * pad}`}
      role="img"
      aria-label="The sketch as the other person has it"
      preserveAspectRatio="xMidYMid meet"
    >
      <g transform="scale(1 -1)" fill="none" stroke="currentColor" strokeWidth={stroke} strokeLinecap="round">
        {Object.entries(data.entities).map(([id, e]) => {
          const d = pathOf(e, pt)
          return d === null ? null : <path key={id} d={d} data-entity={id} strokeDasharray={e.construction ? `${stroke * 4} ${stroke * 3}` : undefined} opacity={e.construction ? 0.5 : 1} />
        })}
      </g>
    </svg>
  )
}
