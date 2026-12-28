import type { WireInput } from './decode'
import { assembly, dc, faceColorsOf, fail, list, names, num, bool, str, studio, tabRoot, otherTab, vec3 } from './tabOutputs'
import type { AssemblyDisplay, DisplayPart, StudioDisplay, TabDisplay, Vec3 } from './types'

/** `loc`: 16 numbers row-major (the server's 4 x 4 flattened), or null. */
function loc(x: unknown, where: string): readonly number[] | null {
  if (x === null || x === undefined) return null
  const rows = list(x, where).map((r, i) => list(r, `${where}[${i}]`).map((v) => num(v, `${where}[${i}]`)))
  if (rows.length !== 4 || rows.some((r) => r.length !== 4)) fail(`${where}: expected a 4 x 4 matrix or null`)
  return rows.flat()
}

function displayPart(x: unknown, where: string): DisplayPart {
  const f = dc(x, 'DisplayPart', where)
  const box = list(f['bbox'], `${where}.bbox`)
  if (box.length !== 2) fail(`${where}.bbox: expected [min, max]`)
  return {
    id: str(f['id'], `${where}.id`),
    name: str(f['name'], `${where}.name`),
    color: list(f['color'], `${where}.color`).map((v) => num(v, `${where}.color`)),
    hidden: bool(f['hidden'], `${where}.hidden`),
    hash: str(f['hash'], `${where}.hash`),
    names: names(f['names'], `${where}.names`),
    faceColors: faceColorsOf(f['face_colors'], where),
    loc: loc(f['loc'], `${where}.loc`),
    mesh: str(f['mesh'], `${where}.mesh`),
    tris: num(f['tris'], `${where}.tris`),
    bbox: [vec3(box[0], `${where}.bbox[0]`), vec3(box[1], `${where}.bbox[1]`)] as readonly [Vec3, Vec3],
    group: str(f['group'], `${where}.group`),
  }
}

/**
 * Decode a GET /documents/<id>/tabs/<tab>/display payload: a Part Studio's {@link StudioDisplay}, an Assembly's
 * {@link AssemblyDisplay}, or the ordinary outputs of any other tab kind (the server passes those through).
 */
export function decodeDisplay(input: WireInput): TabDisplay {
  const { cls, f, common } = tabRoot(input)
  if (cls === 'StudioDisplay') return studio(f, common, displayPart) as StudioDisplay
  if (cls === 'AssemblyDisplay') return assembly(f, common, displayPart) as AssemblyDisplay
  const other = otherTab(cls, f, common)
  if (other === null) fail(`root: ${cls} is not a display manifest (a ${cls} has parts with a BREP)`)
  return other
}
