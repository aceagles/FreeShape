import { useEffect, useState } from 'react'
import { fetchAssemblyTypes } from '../net/api'
import type { AssemblyTypesReply } from '../net/api'
import { MATE_IDS, RELATION_IDS, typeName } from '../tools/defs'
import type { StripDef, ToolDef } from '../tools/defs'
import { space } from '../theme/tokens'
import type { ToolbarCommand } from '../tools/DesktopToolbar'
import type { ToolState } from '../tools/useToolTypes'

/** The mate and relation types of the Assembly tab on screen, from the server; null until it has answered (or when it cannot). */
export type AssemblyTypes = Pick<AssemblyTypesReply, 'mates' | 'relations'>

/**
 * The types of an Assembly tab, asked of the server once per tab. `tab` null (no Assembly on screen) asks nothing. A failed
 * answer leaves null: the toolbar then shows the types by their ids (defs.ts MATE_IDS), without the server's labels.
 */
export function useAssemblyTypes(documentId: string | null, tab: string | null): AssemblyTypes | null {
  const [got, setGot] = useState<{ key: string; types: AssemblyTypes } | null>(null)
  const key = `${documentId}/${tab}`
  useEffect(() => {
    if (documentId === null || tab === null) return
    const ctl = new AbortController()
    fetchAssemblyTypes(documentId, tab, ctl.signal).then(
      (r) => setGot({ key, types: { mates: r.mates, relations: r.relations } }),
      () => {
        // no answer: the toolbar keeps the ids' names
      },
    )
    return () => ctl.abort()
  }, [documentId, tab, key])
  return got !== null && got.key === key ? got.types : null
}

/** The label and help the server gives a type, by tool id (`m_<id>`, `r_<id>`). */
export function typeInfo(types: AssemblyTypes | null): Map<string, { label: string; help: string }> {
  const out = new Map<string, { label: string; help: string }>()
  for (const m of types?.mates ?? []) out.set(`m_${m.id}`, { label: m.label, help: m.help })
  for (const r of types?.relations ?? []) out.set(`r_${r.id}`, { label: r.label, help: r.help })
  return out
}

const tool = (id: string, label: string, icon: string = id): ToolDef => ({ id, label, icon })

/** The Tablet strip's Connector tool. */
export const CONNECTOR_TOOL = 'asm_connector'
/** What Connector says with no instance selected: what it does, and where the other kinds of mate connector come from. */
export const CONNECTOR_SELECT_TEXT =
  'Select an instance, then tap Connector: it adds a mate connector at the origin of that part. For one on a face or edge, tap the face or edge while making a mate, or add a Mate connector in the Part Studio.'

/**
 * The Assembly strip of Tablet mode: Insert, a Mate group with the types of the route, a Relation group, Connector (a mate
 * connector at the origin of each selected instance, FS-78), Move and Fix, Fit.
 * The types come from the route; before it has answered the groups hold the ids' names (see useAssemblyTypes).
 */
export function assemblyStrip(types: AssemblyTypes | null): StripDef[] {
  const named = typeInfo(types)
  const kind = (prefix: 'm' | 'r', ids: readonly string[]): ToolDef[] =>
    (types === null ? ids : (prefix === 'm' ? types.mates : types.relations).map((x) => x.id)).map((id) =>
      tool(`${prefix}_${id}`, named.get(`${prefix}_${id}`)?.label ?? typeName(id)),
    )
  return [
    { kind: 'tool', tool: tool('insert', 'Insert') },
    { kind: 'group', key: 'mate', name: 'Mate', gap: space.s10, tools: kind('m', MATE_IDS) },
    { kind: 'group', key: 'relation', name: 'Relation', tools: kind('r', RELATION_IDS) },
    { kind: 'tool', tool: tool(CONNECTOR_TOOL, 'Connector', 'mate_connector') },
    { kind: 'tool', tool: tool('move', 'Move'), gap: space.s10 },
    { kind: 'tool', tool: tool('asm_fix', 'Fix') },
    { kind: 'tool', tool: tool('fit', 'Fit'), gap: space.s10 },
  ]
}

/** The instances an Assembly selection holds: each instance with anything selected on it, in the order first met. */
export const instancesOf = (items: readonly { instance?: string }[]): string[] => [...new Set(items.flatMap((i) => (i.instance !== undefined && i.instance !== '' ? [i.instance] : [])))]

/** What the shell gives the Assembly toolbar to do its commands. */
export interface AssemblyToolbarEnv {
  types: AssemblyTypes | null
  /** The Assembly on screen, or null while it loads. */
  instances: readonly { id: string; name: string; fixed: boolean; hidden: boolean; connectors?: readonly { kind: string }[] }[]
  /** The instances with anything selected on them. */
  selected: readonly string[]
  /** The Document is read-only here. */
  readOnly: boolean
  /** Why the edit buttons are off while `readOnly` (their tooltip). */
  readOnlyReason?: string
  undo: () => void
  redo: () => void
  setFixedAll: (instances: readonly string[], fixed: boolean) => Promise<void>
  /** A mate connector at an instance's part origin (the server adds nothing when it has one); resolves false when it failed. */
  addOriginConnector: (instance: string) => Promise<boolean>
  view: (command: 'fit' | 'iso') => void
  /** Open the Export dialog (the Desktop row's Export button). */
  openExport: () => void
  /** The Insert panel is open, and the Insert tool (and the I key) opens or closes it. */
  insertOpen: boolean
  toggleInsert: () => void
  /** Tell the person why a button did nothing. */
  say: (title: string, text: string) => void
  /** The type of the mate dialog that is open (it shows pressed), or null. */
  mateType: string | null
  /** Why a mate tool is off now (fewer than two parts, another dialog open, a read-only Document), or null when they are on. */
  mateOff: string | null
  /** Open the mate dialog for a type, or change the type of the one that is open (card I10.6). */
  startMate: (type: string) => void
  /** The type of the relation dialog that is open (it shows pressed), or null. */
  relationType: string | null
  /** Why a relation tool is off now (no mate with a freedom, another dialog open, a read-only Document), or null when they are on. */
  relationOff: string | null
  /** Open the relation dialog for a type, or change the type of the one that is open (card I2.5). */
  startRelation: (type: string) => void
}

/**
 * The Assembly toolbar's buttons the client can do: Undo, Redo, Insert, Fix, Move, Export, Fit and Iso (Iso has a place in the Desktop row
 * only), Connector (the Tablet strip only: the desktop's toolbar has none, its instance menu does), and the eight mate types, which open the mate dialog (card I10.6), and the four relation types, which open the relation dialog (card I2.5). Anything else of the row is not
 * here, so the row disables it as "Desktop only for now". Both modes use the same commands.
 */
export function assemblyCommands(env: AssemblyToolbarEnv): Record<string, ToolbarCommand> {
  const named = typeInfo(env.types)
  const chosen = env.instances.filter((i) => env.selected.includes(i.id))
  const off = env.readOnly ? env.readOnlyReason : undefined
  const out: Record<string, ToolbarCommand> = {
    undo: { run: env.undo, enabled: !env.readOnly, note: off },
    redo: { run: env.redo, enabled: !env.readOnly, note: off },
    fit: { run: () => env.view('fit') },
    iso: { run: () => env.view('iso') },
    export: { run: env.openExport },
    insert: { run: env.toggleInsert, enabled: !env.readOnly && env.mateType === null && env.relationType === null, pressed: env.insertOpen, note: off },
    asm_fix: {
      enabled: !env.readOnly,
      note: off,
      // every selected instance fixed: free them; otherwise fix the ones that are free
      pressed: chosen.length > 0 && chosen.every((i) => i.fixed),
      run: () => {
        if (chosen.length === 0) return env.say('Fix', 'Select an instance to fix or free.')
        const fix = !chosen.every((i) => i.fixed)
        void env.setFixedAll(chosen.filter((i) => i.fixed !== fix).map((i) => i.id), fix)
      },
    },
    [CONNECTOR_TOOL]: {
      enabled: !env.readOnly && env.mateType === null,
      run: () => {
        if (chosen.length === 0) return env.say('Mate connector', CONNECTOR_SELECT_TEXT)
        // an instance takes one origin connector
        const need = chosen.filter((i) => !(i.connectors ?? []).some((c) => c.kind === 'origin'))
        if (need.length === 0) return env.say('Mate connector', `${chosen.length === 1 ? `${chosen[0]!.name} already has` : 'These instances already have'} a mate connector at the origin.`)
        // one at a time: the Assembly takes one edit at once
        void (async () => {
          for (const i of need) if (!(await env.addOriginConnector(i.id))) return
        })()
      },
    },
    move: {
      enabled: !env.readOnly,
      note: off,
      run: () => {
        // the gizmo shows on the one free instance that is selected; this says why it is not there
        if (chosen.length === 0) return env.say('Move', 'Select an instance to move.')
        if (chosen.length > 1) return env.say('Move', 'Select one instance to move.')
        const [one] = chosen
        if (one!.fixed) env.say('Move', `${one!.name} is fixed. Free it first, then move it.`)
        else if (one!.hidden) env.say('Move', `${one!.name} is hidden. Show it first, then move it.`)
      },
    },
  }
  for (const id of MATE_IDS) {
    const info = named.get(`m_${id}`)
    out[`m_${id}`] = {
      run: () => env.startMate(id),
      enabled: env.mateOff === null,
      pressed: env.mateType === id,
      note: env.mateOff ?? undefined,
      label: info === undefined ? undefined : `${info.label} mate`,
      tip: info === undefined ? undefined : `${info.label} mate — ${info.help}`,
    }
  }
  for (const id of RELATION_IDS) {
    const info = named.get(`r_${id}`)
    out[`r_${id}`] = {
      run: () => env.startRelation(id),
      enabled: env.relationOff === null,
      pressed: env.relationType === id,
      note: env.relationOff ?? undefined,
      label: info === undefined ? undefined : `${info.label} relation`,
      tip: info === undefined ? undefined : `${info.label} relation — ${info.help}`,
    }
  }
  return out
}

/** The state of a tool of the Tablet Assembly strip: the mates are on or off by the shell's reason, the relations are the desktop's. */
export function assemblyToolState(id: string, commands: Readonly<Record<string, ToolbarCommand>>): ToolState {
  const cmd = commands[id]
  return cmd === undefined ? 'desktop' : cmd.enabled === false ? 'off' : 'ok'
}
