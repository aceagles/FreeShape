import { decodeWire, intKeyMap, isDataclass, isNdArray } from './decode'
import type { DataclassNode, NdArray, WireInput } from './decode'
import { WireError } from './errors'
import type {
  AssemblyOutputs,
  AxisOut,
  Canvas,
  ElementKind,
  ElementNames,
  FeatureEntry,
  FolderEntry,
  InstanceEntry,
  InstanceFree,
  Manipulator,
  Frame,
  InstanceConnector,
  MateConnector,
  MateEntry,
  RelationEnd,
  RelationEntry,
  Part,
  PartMesh,
  PlaneOut,
  Sketch,
  SketchRegion,
  ConfigRow,
  DrawingOutputs,
  OtherOutputs,
  DrawingPart,
  SheetGroup,
  SheetItem,
  SheetPoint,
  StudioOutputs,
  TabOutputs,
  Vec3,
  VariablesOutputs,
  ViewSnap,
} from './types'

type Fields = Readonly<Record<string, unknown>>

export function fail(what: string): never {
  throw new WireError('bad-structure', what)
}

export function dc(x: unknown, cls: string, where: string): Fields {
  if (!isDataclass(x) || x.cls !== cls) fail(`${where}: expected ${cls}`)
  return (x as DataclassNode).fields
}

export function str(x: unknown, where: string): string {
  return typeof x === 'string' ? x : fail(`${where}: expected a string`)
}

export function num(x: unknown, where: string): number {
  return typeof x === 'number' ? x : fail(`${where}: expected a number`)
}

export function bool(x: unknown, where: string): boolean {
  return typeof x === 'boolean' ? x : fail(`${where}: expected a boolean`)
}

export function list(x: unknown, where: string): unknown[] {
  return Array.isArray(x) ? x : fail(`${where}: expected a list`)
}

export function record(x: unknown, where: string): Record<string, unknown> {
  return typeof x === 'object' && x !== null && !Array.isArray(x) && !(x instanceof Map)
    ? (x as Record<string, unknown>)
    : fail(`${where}: expected an object`)
}

export function vec3(x: unknown, where: string): Vec3 {
  const a = list(x, where)
  if (a.length !== 3) fail(`${where}: expected 3 numbers`)
  return [num(a[0], where), num(a[1], where), num(a[2], where)]
}

function span(x: unknown, where: string): readonly [number, number] | null {
  if (x === null || x === undefined) return null
  const a = list(x, where)
  if (a.length !== 2) fail(`${where}: expected 2 numbers or null`)
  return [num(a[0], where), num(a[1], where)]
}

export function numbers(x: unknown, where: string): number[] {
  return list(x, where).map((v) => num(v, where))
}

export function strings(x: unknown, where: string): string[] {
  return list(x, where).map((v) => str(v, where))
}

function array(x: unknown, where: string, dtype: string, cols: number): NdArray {
  if (!isNdArray(x) || x.dtype !== dtype) fail(`${where}: expected a ${dtype} array`)
  const a = x as NdArray
  const ok = cols === 0 ? a.shape.length === 1 : a.shape.length === 2 && a.shape[1] === cols
  return ok ? a : fail(`${where}: expected shape ${cols === 0 ? '[n]' : `[n, ${cols}]`}, got [${a.shape.join(', ')}]`)
}

// The parts that hold one decoded name map or mesh (a "share" and its "ref"s on the wire, see decode.ts) get one
// ElementNames / PartMesh between them: converted the first time, found here after that. Keyed by the decoded node, so an
// entry goes when its payload does.
const namesOf = new WeakMap<object, ElementNames>()
const meshOf = new WeakMap<object, PartMesh>()

/** Engine 1-based element names -> 0-based. */
export function names(x: unknown, where: string): ElementNames {
  const r = record(x, where)
  const known = namesOf.get(r)
  if (known) return known
  const kind = (k: ElementKind): Map<number, string> => {
    const out = new Map<number, string>()
    for (const [i, name] of intKeyMap(r[k] ?? {})) {
      if (i < 1) fail(`${where}.${k}: engine index ${i} is not 1-based`)
      out.set(i - 1, str(name, `${where}.${k}`))
    }
    return out
  }
  const out: ElementNames = { face: kind('face'), edge: kind('edge'), vertex: kind('vertex') }
  namesOf.set(r, out)
  return out
}

export function mesh(x: unknown, where: string): PartMesh {
  const f = dc(x, 'MeshOut', where)
  const known = meshOf.get(f)
  if (known) return known
  const positions = array(f['verts'], `${where}.verts`, '<f4', 3).data as Float32Array
  const normals = array(f['normals'], `${where}.normals`, '<f4', 3).data as Float32Array
  const indices = array(f['tris'], `${where}.tris`, '<u4', 3).data as Uint32Array
  const triFace = array(f['tri_face'], `${where}.tri_face`, '<i4', 0).data as Int32Array
  const vertices = array(f['vertices'], `${where}.vertices`, '<f4', 3).data as Float32Array
  const triangles = indices.length / 3
  if (triFace.length !== triangles) fail(`${where}: ${triFace.length} face ids for ${triangles} triangles`)
  if (normals.length !== positions.length) fail(`${where}: normals and positions differ in length`)
  const triangleFace = new Int32Array(triFace.length)
  for (let t = 0; t < triFace.length; t++) triangleFace[t] = (triFace[t] as number) - 1
  const faceRanges = list(f['face_ranges'], `${where}.face_ranges`).map((r, i) => {
    const p = numbers(r, `${where}.face_ranges[${i}]`)
    if (p.length !== 2 || (p[0] as number) > (p[1] as number) || (p[1] as number) > triangles) {
      fail(`${where}.face_ranges[${i}]: not a [start, end] inside the ${triangles} triangles`)
    }
    return [p[0] as number, p[1] as number] as const
  })
  const edges = list(f['edge_polys'], `${where}.edge_polys`).map(
    (e, i) => array(e, `${where}.edge_polys[${i}]`, '<f4', 3).data as Float32Array,
  )
  const out: PartMesh = { positions, normals, indices, triangleFace, faceRanges, edges, vertices }
  meshOf.set(f, out)
  return out
}

/** `face_colors` (1-based face -> r g b, or null) as a 0-based map. */
export function faceColorsOf(x: unknown, where: string): Map<number, Vec3> | null {
  if (x === null || x === undefined) return null
  const out = new Map<number, Vec3>()
  for (const [i, c] of intKeyMap(x)) out.set(i - 1, vec3(c, `${where}.face_colors`))
  return out
}

function part(x: unknown, where: string): Part {
  const f = dc(x, 'PartOut', where)
  const brep = f['brep']
  if (!(brep instanceof Uint8Array)) fail(`${where}.brep: expected bytes`)
  const faceColors = faceColorsOf(f['face_colors'], where)
  return {
    id: str(f['id'], `${where}.id`),
    name: str(f['name'], `${where}.name`),
    color: numbers(f['color'], `${where}.color`),
    hidden: bool(f['hidden'], `${where}.hidden`),
    brep: brep as Uint8Array,
    hash: str(f['hash'], `${where}.hash`),
    names: names(f['names'], `${where}.names`),
    mesh: f['mesh'] === null ? null : mesh(f['mesh'], `${where}.mesh`),
    faceColors,
  }
}

function sketch(x: unknown, where: string): Sketch {
  const f = dc(x, 'SketchOut', where)
  const plane = record(f['plane'], `${where}.plane`)
  const regions = list(f['regions'], `${where}.regions`).map((r, i): SketchRegion => {
    const g = record(r, `${where}.regions[${i}]`)
    return {
      c: vec3(g['c'], `${where}.regions[${i}].c`),
      area: num(g['area'], `${where}.regions[${i}].area`),
      loops: num(g['loops'], `${where}.regions[${i}].loops`),
      edges: num(g['edges'], `${where}.regions[${i}].edges`),
    }
  })
  return {
    id: str(f['id'], `${where}.id`),
    name: str(f['name'], `${where}.name`),
    plane: {
      origin: vec3(plane['origin'], `${where}.plane.origin`),
      xdir: vec3(plane['xdir'], `${where}.plane.xdir`),
      normal: vec3(plane['normal'], `${where}.plane.normal`),
    },
    sketch: record(f['sketch'], `${where}.sketch`),
    regions,
    names: names(f['names'], `${where}.names`),
    regionNames: list(f['region_names'], `${where}.region_names`).map((n) =>
      n === null ? null : str(n, `${where}.region_names`),
    ),
    hash: str(f['hash'], `${where}.hash`),
    outlines:
      f['outlines'] === undefined
        ? []
        : list(f['outlines'], `${where}.outlines`).map((o, i) =>
            list(o, `${where}.outlines[${i}]`).map((l, j) =>
              list(l, `${where}.outlines[${i}][${j}]`).map((p, k): readonly [number, number] => {
                const uv = list(p, `${where}.outlines[${i}][${j}][${k}]`)
                return [num(uv[0], `${where}.outlines[${i}][${j}][${k}]`), num(uv[1], `${where}.outlines[${i}][${j}][${k}]`)]
              }),
            ),
          ),
    textOutlines:
      f['text_outlines'] === undefined
        ? {}
        : Object.fromEntries(
            Object.entries(record(f['text_outlines'], `${where}.text_outlines`)).map(([id, loops]) => [
              id,
              list(loops, `${where}.text_outlines.${id}`).map((l, j) =>
                list(l, `${where}.text_outlines.${id}[${j}]`).map((p, k): readonly [number, number] => {
                  const uv = list(p, `${where}.text_outlines.${id}[${j}][${k}]`)
                  return [num(uv[0], `${where}.text_outlines.${id}[${j}][${k}]`), num(uv[1], `${where}.text_outlines.${id}[${j}][${k}]`)]
                }),
              ),
            ]),
          ),
  }
}

function connector(x: unknown, where: string): MateConnector {
  const f = dc(x, 'MateConnectorOut', where)
  const fr = record(f['frame'], `${where}.frame`)
  return {
    id: str(f['id'], `${where}.id`),
    name: str(f['name'], `${where}.name`),
    part: str(f['part'], `${where}.part`),
    frame: { o: vec3(fr['o'], `${where}.frame.o`), z: vec3(fr['z'], `${where}.frame.z`), x: vec3(fr['x'], `${where}.frame.x`) },
    hash: str(f['hash'], `${where}.hash`),
    sketch: str(f['sketch'], `${where}.sketch`),
  }
}

function canvas(x: unknown, where: string): Canvas {
  const f = dc(x, 'CanvasOut', where)
  const px = f['pixels'] === undefined ? [] : numbers(f['pixels'], `${where}.pixels`)
  return {
    id: str(f['id'], `${where}.id`),
    name: str(f['name'], `${where}.name`),
    blob: str(f['blob'], `${where}.blob`),
    origin: vec3(f['origin'], `${where}.origin`),
    xdir: vec3(f['xdir'], `${where}.xdir`),
    ydir: vec3(f['ydir'], `${where}.ydir`),
    normal: vec3(f['normal'], `${where}.normal`),
    width: num(f['width'], `${where}.width`),
    height: num(f['height'], `${where}.height`),
    opacity: f['opacity'] === undefined ? 50 : num(f['opacity'], `${where}.opacity`),
    flipH: f['flip_h'] === undefined ? false : bool(f['flip_h'], `${where}.flip_h`),
    flipV: f['flip_v'] === undefined ? false : bool(f['flip_v'], `${where}.flip_v`),
    selectable: f['selectable'] === undefined ? true : bool(f['selectable'], `${where}.selectable`),
    hidden: f['hidden'] === undefined ? false : bool(f['hidden'], `${where}.hidden`),
    filename: f['filename'] === undefined ? '' : str(f['filename'], `${where}.filename`),
    pixels: px.length === 2 ? [px[0] as number, px[1] as number] : [],
  }
}

function feature(x: unknown, where: string): FeatureEntry {
  const f = dc(x, 'FeatureOut', where)
  const error = f['error']
  const folder = f['folder']
  return {
    id: str(f['id'], `${where}.id`),
    type: str(f['type'], `${where}.type`),
    label: str(f['label'], `${where}.label`),
    name: str(f['name'], `${where}.name`),
    suppressed: bool(f['suppressed'], `${where}.suppressed`),
    error: error === null || error === undefined ? null : str(error, `${where}.error`),
    folder: folder === null || folder === undefined ? null : str(folder, `${where}.folder`),
    hidden: f['hidden'] === undefined ? false : bool(f['hidden'], `${where}.hidden`),
  }
}

function folder(x: unknown, where: string): FolderEntry {
  const f = dc(x, 'FolderOut', where)
  return {
    id: str(f['id'], `${where}.id`),
    name: str(f['name'], `${where}.name`),
    open: bool(f['open'], `${where}.open`),
    suppressed: bool(f['suppressed'], `${where}.suppressed`),
    failed: f['failed'] === undefined ? 0 : num(f['failed'], `${where}.failed`),
  }
}

function mapOf<T>(x: unknown, where: string, each: (v: Record<string, unknown>, w: string) => T): Record<string, T> {
  const out: Record<string, T> = {}
  for (const [k, v] of Object.entries(record(x, where))) out[k] = each(record(v, `${where}.${k}`), `${where}.${k}`)
  return out
}

export function studio<P>(f: Fields, common: Common, mk: (x: unknown, where: string) => P): Omit<StudioOutputs, 'parts' | 'context'> & { readonly parts: readonly P[]; readonly context: readonly P[] } {
  const w = 'StudioOutputs'
  return {
    kind: 'studio',
    ...common,
    parts: list(f['parts'], `${w}.parts`).map((p, i) => mk(p, `${w}.parts[${i}]`)),
    context: list(f['context'], `${w}.context`).map((p, i) => mk(p, `${w}.context[${i}]`)),
    sketches: list(f['sketches'], `${w}.sketches`).map((s, i) => sketch(s, `${w}.sketches[${i}]`)),
    connectors: list(f['connectors'], `${w}.connectors`).map((c, i) => connector(c, `${w}.connectors[${i}]`)),
    // an older payload (a recorded fixture from before card I12.1) has no canvases
    canvases: f['canvases'] === undefined ? [] : list(f['canvases'], `${w}.canvases`).map((c, i) => canvas(c, `${w}.canvases[${i}]`)),
    variables: record(f['variables'], `${w}.variables`) as Record<string, number>,
    planes: mapOf<PlaneOut>(f['planes'], `${w}.planes`, (v, p) => ({ o: vec3(v['o'], p), x: vec3(v['x'], p), n: vec3(v['n'], p) })),
    axes: mapOf<AxisOut>(f['axes'], `${w}.axes`, (v, p) => ({ o: vec3(v['o'], p), d: vec3(v['d'], p), span: span(v['span'], p) })),
    errorRefs: recordOfLists(f['error_refs']),
    // an older payload has none of the tree fields: decode them as an empty tree and say so in `hasTree`
    hasTree: f['features'] !== undefined,
    features: f['features'] === undefined ? [] : list(f['features'], `${w}.features`).map((e, i) => feature(e, `${w}.features[${i}]`)),
    folders: f['folders'] === undefined ? [] : list(f['folders'], `${w}.folders`).map((e, i) => folder(e, `${w}.folders[${i}]`)),
    rollback: f['rollback'] === undefined ? 0 : num(f['rollback'], `${w}.rollback`),
    canUndo: f['can_undo'] === undefined ? false : bool(f['can_undo'], `${w}.can_undo`),
    canRedo: f['can_redo'] === undefined ? false : bool(f['can_redo'], `${w}.can_redo`),
    // an older payload, and every committed one, has none
    manipulators: f['manipulators'] === undefined ? [] : list(f['manipulators'], `${w}.manipulators`).map((m, i) => manipulator(m, `${w}.manipulators[${i}]`)),
    // only a preview of a feature that takes material away has one (FS-78); an older payload has no field
    removed: f['removed'] === undefined || f['removed'] === null ? null : mesh(f['removed'], `${w}.removed`),
    // an older payload has no configuration fields (I1.5)
    configs: f['configs'] === undefined ? [] : list(f['configs'], `${w}.configs`).map((r, i) => configRow(r, `${w}.configs[${i}]`)),
    configNames: f['config_names'] === undefined ? [] : list(f['config_names'], `${w}.config_names`).map((n, i) => str(n, `${w}.config_names[${i}]`)),
    activeConfig: f['active_config'] === undefined ? 0 : num(f['active_config'], `${w}.active_config`),
  }
}

function configRow(x: unknown, where: string): ConfigRow {
  const r = record(x, where)
  const vars = r['vars'] === undefined ? {} : record(r['vars'], `${where}.vars`)
  return {
    name: str(r['name'], `${where}.name`),
    vars: Object.fromEntries(Object.entries(vars).map(([k, v]) => [k, typeof v === 'number' ? String(v) : str(v, `${where}.vars.${k}`)])),
    suppress: r['suppress'] === undefined ? [] : list(r['suppress'], `${where}.suppress`).map((v, i) => str(v, `${where}.suppress[${i}]`)),
  }
}

function manipulator(x: unknown, where: string): Manipulator {
  const m = record(x, where)
  const flip = m['flip']
  const min = m['min']
  return {
    field: str(m['field'], `${where}.field`),
    flip: flip === null || flip === undefined ? null : str(flip, `${where}.flip`),
    origin: vec3(m['origin'], `${where}.origin`),
    dir: vec3(m['dir'], `${where}.dir`),
    value: num(m['value'], `${where}.value`),
    symmetric: bool(m['symmetric'], `${where}.symmetric`),
    snap: str(m['snap'], `${where}.snap`),
    min: min === null || min === undefined ? null : num(min, `${where}.min`),
    label: str(m['label'], `${where}.label`),
  }
}

function frame(x: unknown, where: string): Frame {
  const f = record(x, where)
  return { o: vec3(f['o'], `${where}.o`), z: vec3(f['z'], `${where}.z`), x: vec3(f['x'], `${where}.x`) }
}

function instanceConnector(x: unknown, where: string): InstanceConnector {
  const f = dc(x, 'InstanceConnectorOut', where)
  return {
    id: str(f['id'], `${where}.id`),
    name: str(f['name'], `${where}.name`),
    kind: f['kind'] === 'origin' ? 'origin' : 'connector',
    frame: frame(f['frame'], `${where}.frame`),
    world: frame(f['world'], `${where}.world`),
  }
}

/** A mate end's world frame: null when the end has none (an empty dict). */
function endFrame(x: unknown, where: string): Frame | null {
  const f = dc(x, 'ConnectorOut', where)
  const w = f['world']
  return w === null || w === undefined || Object.keys(record(w, `${where}.world`)).length === 0 ? null : frame(w, `${where}.world`)
}

/** The type and params of a Standard part instance's source ({kind: "standard", type, params}), or undefined for any other source. */
function standardOf(source: unknown): InstanceEntry['standard'] {
  if (typeof source !== 'object' || source === null || Array.isArray(source)) return undefined
  const s = source as Record<string, unknown>
  if (s['kind'] !== 'standard' || typeof s['type'] !== 'string') return undefined
  const params = s['params']
  return { type: s['type'], params: typeof params === 'object' && params !== null && !Array.isArray(params) ? (params as Record<string, unknown>) : {} }
}

function instance(x: unknown, where: string): InstanceEntry {
  const f = dc(x, 'InstanceOut', where)
  const part = f['part']
  const rows = list(f['T'], `${where}.T`).map((r, i) => numbers(r, `${where}.T[${i}]`))
  if (rows.length !== 4 || rows.some((r) => r.length !== 4)) fail(`${where}.T: expected a 4 x 4 matrix`)
  const standard = standardOf(f['source'])
  return {
    id: str(f['id'], `${where}.id`),
    name: str(f['name'], `${where}.name`),
    part: part === null || part === undefined ? null : str(part, `${where}.part`),
    ...(standard === undefined ? {} : { standard }),
    T: rows,
    hidden: bool(f['hidden'], `${where}.hidden`),
    fixed: bool(f['fixed'], `${where}.fixed`),
    color: numbers(f['color'], `${where}.color`),
    // an older payload has none
    connectors: f['connectors'] === undefined ? [] : list(f['connectors'], `${where}.connectors`).map((c, i) => instanceConnector(c, `${where}.connectors[${i}]`)),
    free: instanceFree(f['free']),
  }
}

/** `InstanceOut.free`: null for an older payload, for none, and for one that is not as the contract says (the handles then use the part's axes). */
function instanceFree(x: unknown): InstanceFree | null {
  if (x === null || x === undefined || typeof x !== 'object') return null
  const f = x as Record<string, unknown>
  const v3 = (v: unknown): Vec3 | null => (Array.isArray(v) && v.length === 3 && v.every((n) => typeof n === 'number' && Number.isFinite(n)) ? (v as unknown as Vec3) : null)
  const turn: { axis: Vec3; origin: Vec3 }[] = []
  const slide: { axis: Vec3 }[] = []
  for (const t of Array.isArray(f['turn']) ? (f['turn'] as Record<string, unknown>[]) : []) {
    const axis = v3(t?.['axis'])
    const origin = v3(t?.['origin'])
    if (!axis || !origin) return null
    turn.push({ axis, origin })
  }
  for (const s of Array.isArray(f['slide']) ? (f['slide'] as Record<string, unknown>[]) : []) {
    const axis = v3(s?.['axis'])
    if (!axis) return null
    slide.push({ axis })
  }
  return { turn, slide }
}

function mate(x: unknown, where: string): MateEntry {
  const f = dc(x, 'MateOut', where)
  return {
    id: str(f['id'], `${where}.id`),
    name: str(f['name'], `${where}.name`),
    type: str(f['type'], `${where}.type`),
    suppressed: bool(f['suppressed'], `${where}.suppressed`),
    a: str(dc(f['a'], 'ConnectorOut', `${where}.a`)['instance'], `${where}.a.instance`),
    b: str(dc(f['b'], 'ConnectorOut', `${where}.b`)['instance'], `${where}.b.instance`),
    ends: [endFrame(f['a'], `${where}.a`), endFrame(f['b'], `${where}.b`)],
  }
}

function relationEnd(x: unknown, where: string): RelationEnd {
  const f = record(x, where)
  return { mate: str(f['mate'], `${where}.mate`), dof: str(f['dof'], `${where}.dof`) }
}

function relation(x: unknown, where: string): RelationEntry {
  const f = dc(x, 'RelationOut', where)
  const error = f['error']
  return {
    id: str(f['id'], `${where}.id`),
    name: str(f['name'], `${where}.name`),
    type: str(f['type'], `${where}.type`),
    a: relationEnd(f['a'], `${where}.a`),
    b: relationEnd(f['b'], `${where}.b`),
    ratio: num(f['ratio'], `${where}.ratio`),
    reverse: bool(f['reverse'], `${where}.reverse`),
    suppressed: bool(f['suppressed'], `${where}.suppressed`),
    error: error === null || error === undefined ? null : str(error, `${where}.error`),
  }
}

export function assembly<P>(f: Fields, common: Common, mk: (x: unknown, where: string) => P): Omit<AssemblyOutputs, 'parts'> & { readonly parts: Readonly<Record<string, P>> } {
  const w = 'AssemblyOutputs'
  const parts: Record<string, P> = {}
  for (const [k, v] of Object.entries(record(f['parts'], `${w}.parts`))) parts[k] = mk(v, `${w}.parts.${k}`)
  return {
    kind: 'assembly',
    ...common,
    parts,
    instances: list(f['instances'], `${w}.instances`).map((e, i) => instance(e, `${w}.instances[${i}]`)),
    mates: list(f['mates'], `${w}.mates`).map((e, i) => mate(e, `${w}.mates[${i}]`)),
    // an older payload has none
    relations: f['relations'] === undefined ? [] : list(f['relations'], `${w}.relations`).map((e, i) => relation(e, `${w}.relations[${i}]`)),
    dof: f['dof'] === undefined ? 0 : num(f['dof'], `${w}.dof`),
  }
}

export type Common = Pick<StudioOutputs, 'tab' | 'name' | 'revision' | 'errors' | 'consumes'>

function recordOfLists(x: unknown): Record<string, readonly unknown[]> {
  const out: Record<string, readonly unknown[]> = {}
  for (const [k, v] of Object.entries(record(x, 'error_refs'))) out[k] = list(v, `error_refs.${k}`)
  return out
}

function variables(f: Fields, common: Common): VariablesOutputs {
  const values: Record<string, number> = {}
  for (const [k, v] of Object.entries(record(f['variables'] ?? {}, 'variables'))) values[k] = num(v, `variables.${k}`)
  return {
    kind: 'variables',
    ...common,
    variables: values,
    rows: list(f['rows'] ?? [], 'rows').map((r, i) => {
      const row = record(r, `rows[${i}]`)
      return { name: str(row['name'], `rows[${i}].name`), expression: str(row['expression'], `rows[${i}].expression`) }
    }),
  }
}

function sheetPoint(x: unknown, where: string): SheetPoint {
  const a = list(x, where)
  if (a.length !== 2) fail(`${where}: expected 2 numbers`)
  return [num(a[0], where), num(a[1], where)]
}

/** One drawing item ([kind, layer, owner, ...] in DrawingOutputs.items); null for a kind this client does not draw. */
function sheetItem(x: unknown, where: string): SheetItem | null {
  const a = list(x, where)
  const kind = str(a[0], `${where}[0]`)
  const layer = str(a[1], `${where}[1]`)
  const p = (i: number) => sheetPoint(a[i], `${where}[${i}]`)
  const n = (i: number) => num(a[i], `${where}[${i}]`)
  switch (kind) {
    case 'line':
      return { kind, layer, p0: p(3), p1: p(4) }
    case 'circle':
      return { kind: 'arc', layer, c: p(3), r: n(4), a0: 0, a1: 360 }
    case 'arc':
      return { kind, layer, c: p(3), r: n(4), a0: n(5), a1: n(6) }
    case 'poly':
      return { kind, layer, pts: list(a[3], `${where}[3]`).map((q, i) => sheetPoint(q, `${where}[3][${i}]`)) }
    case 'tri':
      return { kind, layer, pts: [p(3), p(4), p(5)] }
    case 'text':
      return { kind, layer, at: p(3), text: str(a[4], `${where}[4]`), height: n(5), angle: n(6), halign: str(a[7], `${where}[7]`), valign: str(a[8], `${where}[8]`) }
    default:
      return null
  }
}

function drawingParts(x: unknown, where: string): DrawingPart[] {
  return list(x ?? [], where).map((e, i) => {
    const r = record(e, `${where}[${i}]`)
    const part: DrawingPart = { id: str(r['id'], `${where}[${i}].id`), type: str(r['type'], `${where}[${i}].type`) }
    const pos = Array.isArray(r['pos']) && r['pos'].length === 2 ? sheetPoint(r['pos'], `${where}[${i}].pos`) : undefined
    return { ...part, ...(pos ? { pos } : {}), ...(typeof r['text'] === 'string' ? { text: r['text'] } : {}) }
  })
}

function drawing(f: Fields, common: Common): DrawingOutputs {
  const w = 'DrawingOutputs'
  const sheet = record(f['sheet'] ?? {}, `${w}.sheet`)
  const paper = list(f['paper'] ?? [], `${w}.paper`)
  const groups: SheetGroup[] = list(f['items'] ?? [], `${w}.items`).map((g, i) => {
    const r = record(g, `${w}.items[${i}]`)
    const owner = r['owner'] === null || r['owner'] === undefined ? null : str(r['owner'], `${w}.items[${i}].owner`)
    const items = list(r['items'], `${w}.items[${i}].items`).flatMap((it, j) => sheetItem(it, `${w}.items[${i}].items[${j}]`) ?? [])
    return { owner, items }
  })
  return {
    kind: 'drawing',
    ...common,
    paper: paper.length === 2 ? sheetPoint(paper, `${w}.paper`) : [420, 297],
    size: typeof sheet['size'] === 'string' ? sheet['size'] : 'A3',
    portrait: sheet['portrait'] === true,
    views: drawingParts(f['views'], `${w}.views`),
    annots: drawingParts(f['annots'], `${w}.annots`),
    groups,
    snap: drawingSnap(f['snap'], `${w}.snap`),
  }
}

/** DrawingOutputs.snap: per view id, its points, centre flags, lines and circles (card I4.7). */
function drawingSnap(x: unknown, where: string): Record<string, ViewSnap> {
  const out: Record<string, ViewSnap> = {}
  const nums = (q: unknown, n: number, at: string): number[] => {
    const a = list(q, at)
    if (a.length !== n) fail(`${at}: expected ${n} numbers`)
    return a.map((v, i) => num(v, `${at}[${i}]`))
  }
  for (const [view, v] of Object.entries(record(x ?? {}, where))) {
    const r = record(v, `${where}.${view}`)
    const at = (k: string) => `${where}.${view}.${k}`
    out[view] = {
      points: list(r['points'] ?? [], at('points')).map((p, i) => sheetPoint(p, `${at('points')}[${i}]`)),
      centre: list(r['centre'] ?? [], at('centre')).map((c) => c === true),
      lines: list(r['lines'] ?? [], at('lines')).map((l, i) => nums(l, 4, `${at('lines')}[${i}]`) as unknown as readonly [number, number, number, number]),
      circles: list(r['circles'] ?? [], at('circles')).map((c, i) => nums(c, 3, `${at('circles')}[${i}]`) as unknown as readonly [number, number, number]),
    }
  }
  return out
}

/** The root of an outputs or display payload: its class name, fields and the fields every tab kind has. */
export function tabRoot(input: WireInput): { cls: string; f: Fields; common: Common } {
  const root = decodeWire(input)
  if (!isDataclass(root)) fail('root: expected an outputs or display dataclass')
  const { cls, fields: f } = root as DataclassNode
  if (!cls.endsWith('Outputs') && !cls.endsWith('Display')) fail(`root: ${cls} is not an outputs or display class`)
  const errors: Record<string, string> = {}
  for (const [k, v] of Object.entries(record(f['errors'] ?? {}, 'errors'))) errors[k] = str(v, `errors.${k}`)
  const common: Common = {
    tab: str(f['tab'], 'tab'),
    name: str(f['name'], 'name'),
    revision: num(f['revision'], 'revision'),
    errors,
    consumes: strings(f['consumes'], 'consumes'),
  }
  return { cls, f, common }
}

/** The tab kinds that have no parts, decoded from their common fields (and their own); null for a studio or assembly. */
export function otherTab(cls: string, f: Fields, common: Common): VariablesOutputs | DrawingOutputs | OtherOutputs | null {
  if (cls === 'VariablesOutputs') return variables(f, common)
  if (cls === 'DrawingOutputs') return drawing(f, common)
  if (cls === 'StudioOutputs' || cls === 'AssemblyOutputs' || cls.endsWith('Display')) return null
  return { kind: str(f['kind'], 'kind'), ...common }
}

/** Decode a GET /tabs/<id>/outputs payload. A Part Studio is fully typed; other tab kinds give the common fields. */
export function decodeOutputs(input: WireInput): TabOutputs {
  const { cls, f, common } = tabRoot(input)
  if (cls === 'StudioOutputs') return studio(f, common, part) as StudioOutputs
  if (cls === 'AssemblyOutputs') return assembly(f, common, part) as AssemblyOutputs
  return otherTab(cls, f, common) as TabOutputs
}

/** The Element name of face / edge / vertex `index` (0-based) of `part`, or undefined if it has none. */
export function elementName(part: Part, kind: ElementKind, index: number): string | undefined {
  return part.names[kind].get(index)
}

/** The 0-based face a triangle (the three.js raycast `faceIndex`) belongs to, or -1. */
export function faceOfTriangle(mesh: PartMesh, triangle: number): number {
  return mesh.triangleFace[triangle] ?? -1
}
