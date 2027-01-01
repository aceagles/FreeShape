import { useCallback, useEffect, useMemo, useRef, useState, useSyncExternalStore } from 'react'
import type { ReactNode } from 'react'
import type { ConnectionStore } from '../net/connection'
import { addTab, ApiError, closeDocument, deleteTab, fetchDocumentTabs, postEdit, postThumbnail, renameTab, saveDocument, takeOver } from '../net/api'
import { snapshot } from '../viewport/snapshot'
import type { NewTabKind, TabInfo } from '../net/connection'
import { isLoading, LOADING_MODEL } from '../net/connection'
import { useConnection } from '../net/react'
import { PadDemo, padResult } from '../pad/PadDemo'
import type { PadDemoOptions, PadResult } from '../pad/PadDemo'
import { ConfigTable } from '../dialog/ConfigTable'
import { FeatureDialog } from '../dialog/FeatureDialog'
import { useArchiveOpen, useDocumentDownload } from '../files/ArchiveFlow'
import { ExportDialog } from '../files/ExportDialog'
import { Explorer } from '../files/Explorer'
import type { ExplorerMode } from '../files/Explorer'
import { SavedNote } from '../files/SavedNote'
import { useCanvasImage } from '../files/CanvasFlow'
import { fetchCanvasImage } from '../files/canvasApi'
import { UploadProgress } from '../files/UploadProgress'
import type { UploadState } from '../files/UploadProgress'
import { fetchUploadLimit, importDevice, importFailure, insertDevice, insertedText, queuedText } from '../files/filesApi'
import type { StepInsertReply } from '../files/filesApi'
import type { ExportFormat, ExportResult, ImportedTabs } from '../files/filesApi'
import type { PreviewState } from '../dialog/useFeatureDialog'
import { AssemblyPanel } from '../assembly/AssemblyPanel'
import { AssemblyViewport } from '../assembly/AssemblyViewport'
import { connectorItem, instanceItem, selectedInstance } from '../assembly/select'
import type { ViewContextEvent } from '../selection/aimCommit'
import { useAssembly } from '../assembly/useAssembly'
import { StudioTable } from '../variables/StudioTable'
import { SheetView } from '../drawing/SheetView'
import { DrawingStrip } from '../drawing/DrawingStrip'
import { DrawingTools } from '../drawing/tools/store'
import { NumberAsk } from '../drawing/NumberAsk'
import { useDrawingOutputs } from '../drawing/useDrawingOutputs'
import { useVariablesOutputs } from '../variables/useVariables'
import { InsertPanel } from '../assembly/InsertPanel'
import { StandardEdit } from '../assembly/StandardEdit'
import { MateDialog, mateDialogKeys } from '../assembly/MateDialog'
import { RelationDialog, relationDialogKeys } from '../assembly/RelationDialog'
import type { RelationDone, RelationStart } from '../assembly/RelationDialog'
import { deleteRelationEdit, NEED_A_MATE, relationOutputs, renameRelation, suppressRelationEdit } from '../assembly/relationApi'
import type { RelationView } from '../assembly/relationApi'
import type { MateDone, MateStart } from '../assembly/MateDialog'
import { NEED_TWO_PARTS, preselection, previewOutputs } from '../assembly/mates'
import type { MateView } from '../assembly/mates'
import { assemblyCommands, assemblyStrip, assemblyToolState, instancesOf, useAssemblyTypes } from '../assembly/strip'
import { FeaturePanel } from '../features/FeaturePanel'
import { ImportJobRows } from '../features/ImportJobRows'
import { VariablesPanel } from '../features/VariablesPanel'
import { useFeatureEdits } from '../features/useFeatureEdits'
import { useStudioOutputs } from '../features/studioOutputs'
import { PartsLoading } from '../features/PartsLoading'
import { MeasureReadout } from '../measure/MeasureReadout'
import { useMeasure } from '../measure/useMeasure'
import { SelectionChip } from '../selection/SelectionChip'
import { filterKinds, FILTER_KEYS } from '../selection/filter'
import { itemOf, partItem, planeItem, SelectionStore } from '../selection/store'
import { useSelection } from '../selection/useSelection'
import { ASSEMBLY_TOOLBAR, DESKTOP_TOOLBAR, FEATURE_STRIP, RELATION_IDS } from '../tools/defs'
import { picksOf } from '../tools/picks'
import type { Pick } from '../tools/picks'
import { DesktopToolbar } from '../tools/DesktopToolbar'
import { ToolStrip } from '../tools/ToolStrip'
import { stateOf, useToolTypes } from '../tools/useToolTypes'
import { SketchBar } from '../sketch/SketchBar'
import { SketchChip, SketchViewOptions } from '../sketch/SketchChip'
import { DimensionDock, DimensionHint } from '../sketch/DimensionPad'
import { DimensionTool } from '../sketch/dimension'
import { CopyHint, EditDock, EditHint } from '../sketch/EditPad'
import { CopyTools } from '../sketch/tools/copy'
import { CopyDock } from '../sketch/CopyPanel'
import { dockKind, ShapeDock } from '../sketch/ShapeValuePanel'
import { EditTools } from '../sketch/tools/edit'
import { OffsetTools } from '../sketch/tools/offset'
import { OffsetDock, OffsetHint } from '../sketch/OffsetPad'
import { ExtendTools } from '../sketch/tools/extend'
import { ExtendHint } from '../sketch/ExtendHint'
import { useSketchImport } from '../sketch/useSketchImport'
import { TextTools } from '../sketch/tools/text'
import { TextDock, TextHint } from '../sketch/TextDialog'
import { constructionPressed, SketchStore } from '../sketch/store'
import { ConstraintHint, ConstraintNote } from '../sketch/ConstraintNote'
import { attachKeys, keymapFor } from '../input/keys'
import type { KeyCommand } from '../input/keys'
import { sketchKeys } from '../sketch/keys'
import { featureDialogKeys } from '../dialog/FeatureDialog'
import { desktopCommands } from './desktopKeys'
import { ConstraintStore, isConstrainTool } from '../sketch/constraints'
import type { SketchTarget } from '../sketch/store'
import { DiscardSketch } from '../sketch/StartDialogs'
import { startSketch } from '../sketch/start'
import { DESKTOP_SKETCH_TOOLBAR, runSketchTool, SKETCH_STRIP, sketchRowCommands, sketchToolState, stripActive } from '../sketch/strip'
import { StudioViewport } from '../viewport/StudioViewport'
import { planDrop, useFileDrop } from '../viewport/fileDrop'
import type { PreviewLook } from '../viewport/controller'
import type { InstanceEntry, MateEntry, RelationEntry, StudioOutputs } from '../wire'
import { featureListPick } from '../dialog/featureField'
import { DialogArea, DialogHost } from './DialogArea'
import { explainError, explainLoadError } from './errors'
import { DebugPopover, useDebugPanel } from './LinkStatus'
import { LinkUpdates, useLinkUpdates } from './LinkUpdates'
import { ConfirmDialog } from './Modal'
import { ReadOnlyBanner } from './ReadOnlyBanner'
import { ViewOnlyBanner } from '../app/ViewOnlyBanner'
import { ShareDialog } from '../share/ShareDialog'
import { baseWorkspace, pastOf, useWorkspace } from '../net/workspace'
import { PastBanner } from '../versions/PastBanner'
import { useVersions } from '../versions/useVersions'
import type { VersionsApi } from '../versions/useVersions'
import { closeSession } from '../versions/versionsApi'
import { VersionsPanel } from '../versions/VersionsPanel'
import { useWorkspaces } from '../versions/useWorkspaces'
import type { WorkspacesApi } from '../versions/useWorkspaces'
import { WorkspacePicker } from '../versions/WorkspacePicker'
import { canShare, isViewOnly, useMe, VIEW_ONLY_REASON } from '../net/me'
import type { Role } from '../net/me'
import { othersOnTab, tabMarks } from '../presence/presence'
import { usePeople, usePresenceSender } from '../presence/usePresence'
import { ClaimNotices, ClaimPrompts, colourOf, WatchView } from '../claims/ClaimViews'
import type { ClaimViewNames } from '../claims/ClaimViews'
import { ClaimsStore } from '../claims/ClaimsStore'
import type { Claim } from '../claims/claims'
import { LoadErrorBanner } from './LoadErrorBanner'
import { holderPlace } from './holder'
import { TextPrompt } from './TextPrompt'
import { createDrawing } from '../drawing/drawingApi'
import { DrawingMenu } from '../drawing/DrawingMenu'
import { NewDrawing } from '../drawing/NewDrawing'
import { ShellContext } from './ShellContext'
import type { ShellApi } from './ShellContext'
import { TabBar } from './TabBar'
import { TopBar } from './TopBar'
import { Palette } from './Palette'
import { paletteEntries } from './paletteEntries'
import type { PaletteEnv } from './paletteEntries'
import { Shortcuts } from './Shortcuts'
import { ModeProvider, useMode } from './mode'
import { clampLeftWidth, columnWidth, COMPACT_BELOW, desktopColumnWidth, drawerState, drawerWidth, phoneUpright, readLeftWidth, storeLeftWidth } from './layout'
import { Splitter } from './Splitter'
import { isRunnable, MENU_BAR, STANDARD_VIEW_ITEMS } from './menus'
import { useContextMenu } from './Menu'
import { assemblyViewMenu, instanceMenu, mateMenu, relationMenu, sketchViewMenu, studioViewMenu } from './contextMenus'
import type { Commands, MenuItem, MenuState } from './menus'
import { fitToInserted, runViewCommand, viewOnScreen } from '../viewport/viewCommands'
import { ViewVisibility } from '../viewport/visibility'
import { anyPlaneShown, visibilityCommands } from './visibilityCommands'
import { tokenVars } from './vars'
import './shell.css'

/** Why every edit control is off while a past state is on screen. */
const PAST_REASON = 'This is a past state. Go back to the Workspace to edit.'
/** Below this window width the desktop's Home and Search tools show their icons only. */
const NARROW_BELOW = 1180
/** How long leaving a Document waits for its picture to reach the server before going home anyway (FS-78). */
const PICTURE_WAIT_MS = 3000

function useWindowSize(): { width: number; height: number } {
  const [box, setBox] = useState(() => ({ width: window.innerWidth, height: window.innerHeight }))
  useEffect(() => {
    const on = () => setBox((b) => (b.width === window.innerWidth && b.height === window.innerHeight ? b : { width: window.innerWidth, height: window.innerHeight }))
    window.addEventListener('resize', on)
    return () => window.removeEventListener('resize', on)
  }, [])
  return box
}

interface DialogState {
  title: string
  content: ReactNode
  actions?: ReactNode
}

/** Counts the mate dialogs opened, so each is a new component. */
let mateStarts = 0
/** Counts the relation dialogs opened, so each is a new component. */
let relationStarts = 0

/** The small dialog over the page, if one is open. */
type Modal =
  | { kind: 'rename'; tab: TabInfo }
  | { kind: 'renameInstance'; id: string; name: string }
  | { kind: 'renameMate'; id: string; name: string }
  | { kind: 'renameRelation'; id: string; name: string }
  | { kind: 'delete'; tab: TabInfo }
  | { kind: 'leave'; next?: { id: string; name: string } }
  | { kind: 'takeover' }
  | { kind: 'newDrawing' }
  | { kind: 'shortcuts' }
  | { kind: 'discard' }
  | { kind: 'message'; title: string; text: string }
  | { kind: 'confirm'; title: string; text: string; label: string; run: () => void }

declare global {
  interface Window {
    /** Hands tests (and the screenshot script) the shell's API; nothing in the client reads it. */
    __freeshape?: {
      shell: ShellApi
      /** Test hook: open the dialog area with one number field and the pad docked under it (see src/pad/PadDemo.tsx). */
      openPadDemo: (opts?: PadDemoOptions) => void
      /** Test hook: how the last demo pad ended, or null. */
      padResult: () => PadResult | null
      /**
       * Test hook: open a sketch session on the tab on screen (I7.7; the way into a sketch from the screen is card I7.13): an
       * existing sketch feature `{ feature }`, or a new sketch on `{ plane }` (a plane reference as a sketch's plane param stores it).
       */
      openSketch: (target: { feature: string } | { plane: Record<string, unknown> }) => void
    }
  }
}

/**
 * The app shell, built to web/design/layout.html: top bar, tool strip, and under them the feature panel column
 * (with the dialog area over it) beside the viewport. Regions carry the layout's `data-region` names.
 * The connection state in the top bar opens the debug panel (round trips) over the viewport.
 */
export function Shell(props: ShellProps) {
  // the Versions panel and the tab on screen outlast a change of Workspace or past state; everything else is built anew
  // for it, so nothing read from the one left stays on screen
  const workspace = useWorkspace(props.documentId)
  const versions = useVersions(props.store, props.documentId, useMe() !== null)
  const workspaces = useWorkspaces(props.store, props.documentId)
  const [selected, setSelected] = useState<string | null>(null)
  return (
    <ModeProvider>
      <ShellBody key={workspace} {...props} versions={versions} workspaces={workspaces} selected={selected} setSelected={setSelected} />
    </ModeProvider>
  )
}

interface ShellProps {
  store: ConnectionStore
  documentId: string
  version?: string
  /** Hosted mode: the person's role on this Document. View means a view-only Document: the banner shows and every edit control is off. */
  role?: Role | null
  /** Close this Document and go home; `next` is a Document to open there, which the explorer's Documents root asks for. */
  onLeave: (next?: { id: string; name: string }) => void
}

/** What the body is given by `Shell`, which keeps it over a change of Workspace. */
interface ShellBodyProps extends ShellProps {
  versions: VersionsApi
  workspaces: WorkspacesApi
  /** The tab chosen, or null for the first. */
  selected: string | null
  setSelected: (id: string) => void
}

function ShellBody({ store, documentId, version, role, onLeave, versions, workspaces, selected, setSelected }: ShellBodyProps) {
  const mode = useMode()
  const { tabs, document: doc, readOnly: lockReadOnly, holder, client } = useConnection(store)
  const me = useMe()
  // a view-only Document (hosted role view) is read-only for good: there is nobody to take it over from
  const viewOnly = isViewOnly(role)
  // the Document itself takes no change here (the lock is elsewhere, or the role is view): the tab list, Save, the archive
  const past = versions.past
  const docReadOnly = lockReadOnly || viewOnly || past !== null
  const [sharing, setSharing] = useState(false)
  // One selection for the view, the chip and the Parts list; a part is one kind of item in it (see ShellApi.selection)
  const [selection] = useState(() => new SelectionStore())
  const picked = useSelection(selection)
  const people = usePeople(store)
  const [pickedFeature, setPickedFeature] = useState<{ tab: string; id: string; revision: number } | null>(null)
  const [collapsed, setCollapsed] = useState(false)
  // FS-78, a phone held upright: the column is a drawer over the view, shut until its button in the top bar opens it.
  // Kept apart from `collapsed`, so the phone turned on its side finds the column as it was left there.
  const [drawerOpen, setDrawerOpen] = useState(false)
  const [drawerShut, setDrawerShut] = useState(false)
  // Desktop mode: the width the left column was dragged to (kept per device), and the viewport a dialog floats over
  const [leftWidth, setLeftWidth] = useState(readLeftWidth)
  const [viewportEl, setViewportEl] = useState<HTMLElement | null>(null)
  const [dialog, setDialog] = useState<DialogState | null>(null)
  // the Export dialog (card I11.9): over the panel like a feature dialog; `format` is the one a menu item names
  // the Part Studio tab whose Configurations table is open (card I1.7)
  const [configuring, setConfiguring] = useState<string | null>(null)
  const [exporting, setExporting] = useState<{ tab: string; format?: ExportFormat } | null>(null)
  // the tab whose Insert panel is open (card I10.1)
  const [inserting, setInserting] = useState<string | null>(null)
  // the mate dialog (card I10.6): what opened it, the preview it draws, and the last preview kept until an accepted mate's revision arrives
  const [mateStart, setMateStart] = useState<MateStart | null>(null)
  // the Edit dialog of a Standard part instance (I2.8): its tab and id
  const [editStandard, setEditStandard] = useState<{ tab: string; id: string } | null>(null)
  const [mateView, setMateView] = useState<MateView | null>(null)
  const [mateHold, setMateHold] = useState<{ view: MateView; until: number } | null>(null)
  // the relation dialog (card I2.5): the same three
  const [relStart, setRelStart] = useState<RelationStart | null>(null)
  const [relView, setRelView] = useState<RelationView | null>(null)
  const [relHold, setRelHold] = useState<{ view: RelationView; until: number } | null>(null)
  // the file explorer (I11.7): the Component library and the two imports; the mode says which button of an entry leads
  const [exploring, setExploring] = useState<ExplorerMode | null>(null)
  // what the last STEP inserted from the explorer said, for the Insert panel that shows again when the explorer closes (I11.11)
  const [insertNote, setInsertNote] = useState<string | null>(null)
  // where a saved export went (I11.14): a note until it is dismissed or the next export
  const [savedNote, setSavedNote] = useState<string | null>(null)
  const dismissSaved = useCallback(() => setSavedNote(null), [])
  // the feature dialog open over the panel (the dialog area is its own: it carries Cancel and Accept), and the preview it drew
  const [editing, setEditing] = useState<{ tab: string; id: string; name: string; create?: { type: string; picks: Pick[]; params?: Record<string, unknown> } } | null>(null)
  const [preview, setPreview] = useState<(PreviewState & { feature: string; tab: string }) | null>(null)
  // the model the open dialog picks against (card F3): drawn while the dialog is open, with its preview as a ghost over it
  const [dialogBase, setDialogBase] = useState<StudioOutputs | null>(null)
  // after Accept the preview stays drawn until the revision it made arrives, so the view does not flash the old model
  const [holdUntil, setHoldUntil] = useState<number | null>(null)
  const debug = useDebugPanel()
  const linkUpdates = useLinkUpdates(store, documentId, me !== null)
  // the right-click menus of the view, the Instances and Mates lists (card I9.10); the Features, Parts and tab menus open from their own components
  const context = useContextMenu()
  // the sketch this client has open (one at a time, kept on the server); the sketch strip and view show it on its tab
  const [sketchStore] = useState(() => new SketchStore(store))
  const [drawingTools] = useState(() => new DrawingTools())
  useEffect(() => {
    sketchStore.attach()
    return () => sketchStore.detach()
  }, [sketchStore])
  const sketch = useSyncExternalStore(sketchStore.subscribe, sketchStore.getState)
  // the Constrain group: which tools fit the selection (the server says), and Delete on a selected constraint
  const [constraints] = useState(() => new ConstraintStore(sketchStore, store))
  // the keyboard's commands now: Desktop mode's are built on every render (desktopKeys.ts); the keymap is the mode's
  const keys = useRef<{ mode: string; desktop: Record<string, KeyCommand> }>({ mode, desktop: {} })
  useEffect(() => {
    constraints.attach()
    // the keyboard: one listener, one keymap (input/keys.ts). Tablet: Esc leaves constraint pick mode first, then steps back in
    // the sketch, Delete removes a selected constraint. Desktop: the desktop's keys (input/bindings.ts)
    const tablet = sketchKeys(sketchStore, constraints)
    const off = attachKeys(
      () => (keys.current.mode === 'desktop' ? keys.current.desktop : tablet),
      () => keymapFor(keys.current.mode === 'desktop' ? 'desktop' : 'tablet'),
    )
    return () => {
      off()
      constraints.detach()
    }
  }, [constraints, sketchStore])
  const constraintState = useSyncExternalStore(constraints.subscribe, constraints.getState)
  // the Dimension tool of that sketch (I7.11): its pad opens in the dialog area, through refs to what is built further down
  const [dock] = useState(() => new DimensionDock())
  const [dimension] = useState(() => new DimensionTool({ sketch: sketchStore, transport: store, openPad: dock.open, closePad: dock.close }))
  useEffect(() => {
    dimension.attach()
    return () => dimension.detach()
  }, [dimension])
  // the Dimension tool is on while it is the sketch's tool (the strip, the quick menu and a tool tapped again all go through the store)
  useEffect(() => {
    dimension.setActive(sketch.tool === 'dimension')
  }, [dimension, sketch.tool, sketch.toolSeq])
  // Trim, Corner fillet and Use edge (I7.12): the radius pad opens in the dialog area like the Dimension pad
  const [editDock] = useState(() => new EditDock())
  const [edit] = useState(() => new EditTools({ sketch: sketchStore, transport: store, openPad: editDock.open, closePad: editDock.close }))
  useEffect(() => {
    edit.attach()
    return () => edit.detach()
  }, [edit])
  // Offset (I3.6): the distance pad and the Both sides toggle open in the dialog area; the Drag handle is the sketch layer's
  const [offsetDock] = useState(() => new OffsetDock())
  const [offset] = useState(() => new OffsetTools({ sketch: sketchStore, transport: store, openPad: offsetDock.open, closePad: offsetDock.close }))
  useEffect(() => {
    offset.attach()
    return () => offset.detach()
  }, [offset])
  // Extend (I3.7): a line is lengthened at the end nearer the pen; its hint is all it shows
  // Text (I3.9): a Commit places the corner and opens the text dialog in the dialog area; a Commit on a text edits it
  const [textDock] = useState(() => new TextDock())
  const [text] = useState(() => new TextTools({ sketch: sketchStore, transport: store, openDialog: textDock.open, closeDialog: textDock.close }))
  useEffect(() => {
    text.attach()
    return () => text.detach()
  }, [text])
  const [extend] = useState(() => new ExtendTools({ sketch: sketchStore, transport: store }))
  useEffect(() => {
    extend.attach()
    return () => extend.detach()
  }, [extend])
  // Mirror (I14.2), and the patterns after it: the copy tools collect picks, preview and send in one place
  const [copyDock] = useState(() => new CopyDock())
  const [copy] = useState(() => new CopyTools({ sketch: sketchStore, transport: store, openPanel: copyDock.open, closePanel: copyDock.close, variables: copyDock.variables }))
  useEffect(() => {
    copy.attach()
    return () => copy.detach()
  }, [copy])
  const dimensionOn = useSyncExternalStore(dimension.subscribe, dimension.getState).active
  const [modal, setModal] = useState<Modal | null>(null)
  // the Search tools palette (card I9.11): Desktop mode only; nothing in Tablet mode opens it
  const [paletteOpen, setPaletteOpen] = useState(false)
  const [saving, setSaving] = useState(false)
  const { width, height } = useWindowSize()

  const currentTab = tabs.some((t) => t.id === selected) ? selected : (tabs[0]?.id ?? null)
  // I3.2: the current tab's model is still loading on the server; every tool that needs it is off until it is ready
  const tabLoading = isLoading(tabs.find((t) => t.id === currentTab))
  const readOnly = docReadOnly || tabLoading
  const readOnlyWhy = past !== null ? PAST_REASON : viewOnly ? VIEW_ONLY_REASON : lockReadOnly ? 'This Document is open read-only here' : LOADING_MODEL
  const currentTabRef = useRef(currentTab)
  const docId = useRef(doc?.id ?? null)
  useEffect(() => {
    currentTabRef.current = currentTab
    docId.current = doc?.id ?? null
  })
  // a sketch is open here when it is open at all and belongs to the tab on screen
  const sketchHere = sketch.open && sketch.view !== null && sketch.view.tab === currentTab
  const desktop = mode === 'desktop'
  const column = desktop ? desktopColumnWidth(width, collapsed, leftWidth) : columnWidth(width, collapsed)
  const tabKind = tabs.find((t) => t.id === currentTab)?.kind ?? null
  // presence (card I3.6): say where one is and what is selected; mark the tabs others are on; draw their selections under one's own
  usePresenceSender(store, currentTab, picked.items)
  const tabPresence = useMemo(() => tabMarks(people, me?.id ?? null), [people, me])
  const othersHere = useMemo(() => othersOnTab(people, me?.id ?? null, currentTab), [people, me, currentTab])
  const variableStudio = useVariablesOutputs(store, currentTab, tabKind === 'variables')
  const drawingOutputs = useDrawingOutputs(store, currentTab, tabKind === 'drawing')
  // one edit of the Drawing on screen, from the drawing tools (card I4.5)
  const sendDrawingEdit = useCallback(
    async (edit: Record<string, unknown>) => {
      if (currentTab !== null) await postEdit(documentId, currentTab, edit, client, null)
    },
    [documentId, currentTab, client],
  )
  // only a Part Studio's manifest is fetched (card I2.4): the loader keeps the last one while another kind of tab is open
  const { outputs, error: studioError, retry: retryStudio, meshes: studioMeshes } = useStudioOutputs(store, tabKind === 'studio' ? currentTab : null)
  // the outputs of the tab on screen (the loader keeps the last Part Studio's while an Assembly is open)
  const studio = outputs !== null && outputs.tab === currentTab && tabKind === 'studio' ? outputs : null
  // a feature stays selected until the selection of the view changes (the stamp), and the other way round: picking clears it
  // (a Selectable canvas picked in the view selects its own row, card I12.5)
  const canvasItem = picked.items.length === 1 && picked.items[0]!.kind === 'canvas' ? picked.items[0]! : null
  const pickedCanvas = studio !== null && canvasItem?.key != null && studio.features.some((f) => f.id === canvasItem.key) ? canvasItem.key : null
  const selectedFeature =
    pickedCanvas ?? (studio !== null && pickedFeature?.tab === currentTab && pickedFeature.revision === picked.revision && studio.features.some((f) => f.id === pickedFeature.id)
      ? pickedFeature.id
      : null)

  // the Parts list shows a part as selected when it is the one thing selected
  const only = picked.items.length === 1 ? picked.items[0]! : null
  const selectedPart = studio !== null && only?.kind === 'part' && studio.parts.some((p) => p.id === only.part) ? only.part : null

  const selectedPartIds = useMemo(() => (studio === null ? [] : picked.items.flatMap((i) => (i.kind === 'part' && i.part !== null ? [i.part] : []))), [studio, picked.items])

  // what is selected belongs to the tab on screen: a tab change empties it
  useEffect(() => {
    selection.clear()
    // eslint-disable-next-line react-hooks/set-state-in-effect
    setEditing(null)
    setExporting(null)
    setInserting(null)
    setInsertNote(null)
    setMateStart(null)
    setMateHold(null)
    setRelStart(null)
    setRelHold(null)
  }, [currentTab, selection])

  const api = useMemo<ShellApi>(
    () => ({
      openDialog: (title, content, actions) => {
        if (editing !== null || mateStart !== null || relStart !== null) return
        // Tablet mode: the dialog area is the column's own box, so the column opens for it. Desktop mode: it floats over
        // the viewport, so a column collapsed in a sketch stays collapsed under the Dimension box.
        if (mode !== 'desktop') setCollapsed(false)
        setDialog({ title, content, actions })
      },
      closeDialog: () => setDialog(null),
      dialogOpen: dialog !== null || editing !== null || exporting !== null || exploring !== null || mateStart !== null || relStart !== null,
      panelCollapsed: collapsed,
      setPanelCollapsed: setCollapsed,
      selectedFeature,
      selectFeature: (id) => {
        // a dialog's active field wants features (FS-78): the row is the field's, as on the desktop, and is not selected
        if (id !== null && featureListPick(id)) return
        // a dialog's active field takes planes (FS-78): the row of a plane feature acts as a tap on that plane in the view, as an Origin row does
        if (id !== null && selection.dialogOpen && new Set(selection.pickFilter ?? []).has('plane') && studio?.features.some((f) => f.id === id && f.type === 'plane')) return selection.listPick(planeItem(id))
        if (id !== null) selection.clear()
        setPickedFeature(id === null || currentTab === null ? null : { tab: currentTab, id, revision: selection.getState().revision })
      },
      selectedPart,
      selectPart: (id) => {
        if (id !== null) selection.set([partItem(id)])
        else if (selection.getState().items.every((i) => i.kind === 'part')) selection.clear()
      },
      selection,
    }),
    [mode, dialog, editing, exporting, exploring, mateStart, relStart, collapsed, selectedFeature, selectedPart, currentTab, selection, studio],
  )
  // the dialog area closed under the Dimension pad (its close button): the dimension is given up
  useEffect(() => {
    if (!api.dialogOpen) {
      dimension.padGone()
      edit.padGone()
      offset.padGone()
      text.dialogGone()
      copy.panelGone()
    }
  }, [api, dimension, edit, offset, text, copy])
  useEffect(() => {
    window.__freeshape = {
      shell: api,
      openPadDemo: (o = {}) =>
        api.openDialog(o.title ?? 'Extrude 1', <PadDemo label={o.label ?? 'Depth'} value={o.value ?? '25 mm'} variables={o.variables ?? ['depth', 'width', 'wall']} />),
      padResult,
      openSketch: (target) => {
        const tab = currentTabRef.current
        if (tab !== null && docId.current !== null) sketchStore.open({ document: docId.current, tab, ...target } as SketchTarget)
      },
    }
    return () => {
      delete window.__freeshape
    }
  }, [api, sketchStore])

  const name = doc?.name ?? 'This Document'
  const dirty = !docReadOnly && tabs.some((t) => t.dirty)
  const closeModal = useCallback(() => setModal(null), [])
  const fail = (title: string, e: unknown) => setModal({ kind: 'message', title, text: explainError(e, name) })
  const failText = useCallback((title: string, text: string) => setModal({ kind: 'message', title, text }), [])
  const featureName = useCallback((id: string) => studio?.features.find((f) => f.id === id)?.name ?? id, [studio])
  const edits = useFeatureEdits({ store, tab: tabKind === 'studio' ? currentTab : null, readOnly, documentName: name, onError: failText, hosted: me !== null, featureName })

  const editingHere = editing !== null && editing.tab === currentTab ? editing : null
  const panelEdits = useMemo(() => (editingHere ? { ...edits, disabled: true } : edits), [edits, editingHere])
  const startEdit = useCallback(
    (feature: { id: string; name: string }) => {
      if (currentTab === null || dialog !== null || readOnly) return
      // a sketch is edited in the sketch session, not in a feature dialog
      if (studio?.features.find((f) => f.id === feature.id)?.type === 'sketch') {
        if (docId.current !== null) sketchStore.open({ document: docId.current, tab: currentTab, feature: feature.id })
        return
      }
      setCollapsed(false)
      setExporting(null)
      setExploring(null)
      setPreview(null)
      setDialogBase(null)
      setHoldUntil(null)
      setEditing({ tab: currentTab, id: feature.id, name: feature.name })
    },
    [currentTab, dialog, readOnly, studio, sketchStore],
  )
  // a mouse double click (`_viewport_double`): a sketch's region opens the sketch, a plane of the studio opens its dialog; nothing else, and nothing while a dialog or a sketch has the view
  useEffect(() => {
    selection.setDoubleClickHandler((item) => {
      if (tabKind !== 'studio' || studio === null || editingHere !== null || dialog !== null || sketch.open || sketch.opening) return
      const id = item.kind === 'region' ? item.part : item.kind === 'plane' || item.kind === 'canvas' ? item.key : null
      const feature = id === null ? undefined : studio.features.find((f) => f.id === id && (item.kind === 'region' ? f.type === 'sketch' : f.type === item.kind))
      if (feature !== undefined) startEdit(feature)
    })
    return () => selection.setDoubleClickHandler(null)
  })
  const endEdit = useCallback((r: { accepted: boolean; revision: number | null }) => {
    setEditing(null)
    setDialogBase(null)
    if (r.accepted && r.revision !== null) setHoldUntil(r.revision)
    else setPreview(null)
  }, [])
  // Feature claims (hosted only, I4.5): who has which feature open, the watch view of a claimed one, the requests for ours.
  const [claims] = useState(() => new ClaimsStore(store, { document: () => store.getState().document?.id ?? null }))
  useEffect(() => {
    claims.attach()
    return () => claims.detach()
  }, [claims])
  const claimState = useSyncExternalStore(claims.subscribe, claims.getState)
  // after a grant or take-over the new holder opens the feature itself (the server opens nothing): once its tab is on screen
  const [openGranted, setOpenGranted] = useState<{ claim: Claim; seq: number } | null>(null)
  const openedSeq = useRef(0)
  const editingRef = useRef(editing)
  const studioRef = useRef(studio)
  useEffect(() => {
    editingRef.current = editing
    studioRef.current = studio
    claims.setHooks({
      onGranted: (c) => {
        setSelected(c.tab)
        setOpenGranted((g) => ({ claim: c, seq: (g?.seq ?? 0) + 1 }))
      },
      onLost: (l) => {
        sketchStore.lost(l.tab, l.feature)
        const e = editingRef.current
        if (e !== null && e.tab === l.tab && e.id === l.feature) endEdit({ accepted: false, revision: null })
      },
    })
  })
  useEffect(() => {
    if (openGranted === null || openedSeq.current === openGranted.seq || studio === null || currentTab !== openGranted.claim.tab || dialog !== null || editingHere !== null || sketch.open || sketch.opening) return
    openedSeq.current = openGranted.seq
    const f = studio.features.find((x) => x.id === openGranted.claim.feature)
    // eslint-disable-next-line react-hooks/set-state-in-effect
    if (f !== undefined) startEdit(f)
  }, [openGranted, studio, currentTab, dialog, editingHere, sketch.open, sketch.opening, startEdit])
  // the server lists no claims: ask which of the known ones still stand when the model moves
  const studioRevision = studio?.revision ?? null
  useEffect(() => {
    if (me !== null) claims.verify()
  }, [claims, me, studioRevision])
  const claimNames = useCallback<ClaimViewNames>(
    (tab, feature) => (tab === currentTabRef.current ? studioRef.current?.features.find((f) => f.id === feature)?.name : undefined) ?? 'this feature',
    [],
  )
  const claimBadges = useMemo(() => {
    const m = new Map<string, { name: string; colour?: string }>()
    for (const c of Object.values(claimState.claims)) if (c.tab === currentTab && c.holder.person !== me?.id) m.set(c.feature, { name: c.holder.name, colour: colourOf(people, c.holder.person) })
    return m
  }, [claimState.claims, currentTab, people, me])
  // what each tool can do with the selection, from the server; a tool tap opens the create dialog with the selection as picks
  const picks = useMemo(() => picksOf(picked.items), [picked.items])
  // not asked in a past state or by a viewer: the server counts the feature types as a dialog route and refuses them
  const toolTypes = useToolTypes(doc?.id ?? null, tabKind === 'studio' ? currentTab : null, studio?.revision ?? 0, picks, editing !== null || dialog !== null || past !== null || viewOnly)
  const startTool = useCallback(
    (type: string, withPicks?: Pick[], params?: Record<string, unknown>) => {
      if (currentTab === null || tabKind !== 'studio' || editing !== null || dialog !== null || readOnly) return false
      setCollapsed(false)
      setExporting(null)
      setExploring(null)
      setPreview(null)
      setHoldUntil(null)
      setEditing({ tab: currentTab, id: '', name: toolTypes?.get(type)?.label ?? type, create: { type, picks: withPicks ?? picks, ...(params !== undefined ? { params } : {}) } })
      // the tool took the selection; the dialog's active field takes the next picks
      selection.clear()
      return true
    },
    [currentTab, tabKind, editing, dialog, readOnly, toolTypes, picks, selection],
  )
  // the Canvas tool (card I12.5): the device's picker for a PNG or JPEG, then the generic dialog for a new canvas on the uploaded
  // image, with the selected face picked. Starting the dialog closes the explorer and the Export dialog, as every tool does.
  const startToolRef = useRef(startTool)
  useEffect(() => {
    startToolRef.current = startTool
  })
  const canvasImage = useCanvasImage(doc !== null && currentTab !== null && tabKind === 'studio' && !readOnly ? { document: doc.id, tab: currentTab, client } : null, (up) => {
    if (!startToolRef.current('canvas', undefined, { blob: up.blob, filename: up.filename })) failText('Canvas', 'Another dialog is open. Finish or cancel it, then add the image again.')
  })
  // the Sketch tool: a new sketch on the selected plane or face, else on the default plane (FS-78: the sketch chip's plane
  // selector changes it afterwards; nothing is asked first)
  const beginSketch = useCallback(
    (onItems?: typeof picked.items) => {
      if (currentTab === null || docId.current === null || tabKind !== 'studio' || readOnly) return
      const target = { document: docId.current, tab: currentTab }
      startSketch({ ...target, store: sketchStore, items: onItems ?? picked.items }).then(
        (r) => (r === null ? selection.clear() : failText('Could not start the sketch', r)),
        (e) => fail('Could not start the sketch', e),
      )
    },
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [currentTab, tabKind, readOnly, sketchStore, picked.items, selection, failText],
  )
  // a sketch.open the server refuses leaves no sketch open, so the sketch chip that shows refusals is not there: say it here (F12)
  useEffect(
    () =>
      sketchStore.subscribe(() => {
        const s = sketchStore.getState()
        if (s.open || s.opening || s.error === null) return
        failText('Could not start the sketch', s.error)
        sketchStore.clearError()
      }),
    [sketchStore, failText],
  )
  // Shift+E / Shift+W in a sketch (the desktop's _feature_from_sketch): the sketch is finished, and once the revision it made
  // has arrived the feature opens with the sketch's regions picked. A new sketch is the one the Part Studio did not have before.
  const afterSketch = useRef<{ type: string; feature: string | null; known: ReadonlySet<string> } | null>(null)
  useEffect(() => {
    const p = afterSketch.current
    if (p === null || sketch.open || sketch.committed === null || studio === null || studio.revision < sketch.committed) return
    afterSketch.current = null
    const made = studio.sketches.find((k) => (p.feature !== null ? k.id === p.feature : !p.known.has(k.id)))
    startTool(p.type, made ? made.regions.map((_, i): Pick => ({ part: made.id, kind: 'region', index: i + 1 })) : undefined)
  }, [sketch.open, sketch.committed, studio, startTool])
  // where this tab's canvases fetch their pictures (card I12.5); the same function while the tab is, so the textures are kept
  const canvasDoc = doc?.id ?? null
  const canvasImages = useMemo(() => (canvasDoc !== null && currentTab !== null ? (blob: string) => fetchCanvasImage(canvasDoc, currentTab, blob, client) : null), [canvasDoc, currentTab, client])
  // the preview is its dialog's tab's: `holdUntil` is a revision of that tab, and another Part Studio (a new one starts at 0) must not draw it
  const showPreview = preview !== null && preview.tab === currentTab && (editingHere !== null || (holdUntil !== null && (studio?.revision ?? 0) < holdUntil))
  // while a dialog is open the view draws its base (what picks resolve against) and the preview as a ghost over it;
  // until the base has arrived, and after Accept, the preview itself is drawn as before
  const base = editingHere !== null && dialogBase !== null && dialogBase.tab === editingHere.tab ? dialogBase : null
  const drawn = base ?? (showPreview ? preview.outputs : studio)
  const look: PreviewLook | null = showPreview ? { number: preview.number, feature: preview.feature, ghost: base === null ? null : preview.outputs } : null
  const variables = useMemo(() => Object.keys(studio?.variables ?? {}).map((n) => n.replace(/^#/, '')), [studio])
  useEffect(() => dock.bind(api, variables))
  useEffect(() => drawingTools.setPadHost({ open: (req) => api.openDialog(req.title, <NumberAsk key={req.title} req={req} tools={drawingTools} />), close: api.closeDialog }))
  useEffect(() => editDock.bind(api, variables))
  useEffect(() => offsetDock.bind(api, variables))
  useEffect(() => textDock.bind(api))
  useEffect(() => copyDock.bind(api, variables))
  // the Polygon's sides and mode, and the Slot's width and Ellipse's minor radius, are in the dialog area for as long as the tool is on
  const [shapeDock] = useState(() => new ShapeDock())
  useEffect(() => {
    shapeDock.bind(api)
    shapeDock.sync(sketchStore, dockKind(sketch.open, sketch.tool))
  })
  const assembly = useAssembly({ store, tab: currentTab, tabKind, readOnly, documentName: name, onError: failText })
  // the model of the tab on screen did not load: said in a banner, and in the panel in place of its "Loading" line (FS-78)
  const loadError =
    tabKind === 'studio' && studioError !== null
      ? { what: 'Part Studio', stale: studio !== null, text: explainLoadError(studioError), onRetry: retryStudio }
      : tabKind === 'assembly' && assembly.loadError !== null
        ? { what: 'Assembly', stale: assembly.outputs !== null, text: assembly.loadError, onRetry: assembly.retry }
        : null
  // the visibility keys (card I9.8): the View settings kept per tab here, the parts' and sketches' eyes kept on the server
  const [visibility] = useState(() => new ViewVisibility())
  const tabView = visibility.tab(`${doc?.id ?? ''}:${currentTab ?? ''}`)
  const viewState = useSyncExternalStore(tabView.subscribe, tabView.getState)
  // Desktop mode's Select menu (I9.14): this tab's filter goes to every pick and to the box; Tablet mode has none
  useEffect(() => {
    selection.setUserFilter(desktop ? filterKinds(viewState.select) : undefined)
  }, [selection, desktop, viewState.select])
  const assemblyTypes = useAssemblyTypes(documentId, tabKind === 'assembly' ? currentTab : null)
  // The mate dialog (card I10.6): the strip's and toolbar's mate tools, Shift+F, Shift+R and Shift+L, and Edit on a mate open it in the dialog area.
  // It takes the area from the Insert panel, the explorer and Export (they close, as every tool closes them) and refuses to start while another dialog has it.
  const mateOpen = mateStart !== null && mateStart.tab === currentTab && tabKind === 'assembly'
  // the relation dialog (card I2.5) takes the area the same way; `mating` is true while either is open (every busy check below holds for both)
  const relating = relStart !== null && relStart.tab === currentTab && tabKind === 'assembly'
  const mating = mateOpen || relating
  const partCount = assembly.outputs?.instances.filter((i) => i.part !== null).length ?? 0
  const mateOff = readOnly ? readOnlyWhy : assembly.outputs === null || partCount < 2 ? NEED_TWO_PARTS : dialog !== null ? 'Finish or cancel the open dialog first' : null
  const beginMate = (what: MateStart['what']) => {
    if (currentTab === null || tabKind !== 'assembly') return
    setCollapsed(false)
    setExporting(null)
    setExploring(null)
    setInserting(null)
    setInsertNote(null)
    setMateHold(null)
    setRelHold(null)
    setMateStart({ seq: ++mateStarts, tab: currentTab, what })
  }
  const startMate = (type: string) => {
    if (tabKind !== 'assembly' || readOnly) return
    // a mate tool pressed while the dialog is open changes its type
    if (mateOpen) return mateDialogKeys()?.setType(type)
    if (relating) return failText('Mate', 'Finish or cancel the open relation first.')
    if (mateOff !== null) return failText('Mate', mateOff)
    beginMate({ type, ...preselection(picked.items) })
  }
  const editMate = (id: string) => {
    if (readOnly || tabKind !== 'assembly') return
    if (mating) return failText('Mate', mateOpen ? 'Finish or cancel the open mate first.' : 'Finish or cancel the open relation first.')
    if (dialog !== null) return failText('Mate', mateOff ?? 'Finish or cancel the open dialog first')
    beginMate({ mate: id })
  }
  const endMate = (done: MateDone) => {
    setMateStart(null)
    // an accepted mate keeps drawing as previewed until the revision it made has arrived
    if (done.accepted && done.view !== null && done.revision !== null) setMateHold({ view: done.view, until: done.revision })
  }
  // The relation dialog (card I2.5): the strip's and toolbar's relation tools, and Edit on a relation, open it as the mate dialog opens
  const relationOff = readOnly ? 'This Document is open read-only here' : (assembly.outputs?.mates.length ?? 0) === 0 ? NEED_A_MATE : dialog !== null ? 'Finish or cancel the open dialog first' : mateOpen ? 'Finish or cancel the open mate first' : null
  const beginRelation = (what: RelationStart['what']) => {
    if (currentTab === null || tabKind !== 'assembly') return
    setCollapsed(false)
    setExporting(null)
    setExploring(null)
    setInserting(null)
    setInsertNote(null)
    setMateHold(null)
    setRelHold(null)
    setRelStart({ seq: ++relationStarts, tab: currentTab, what })
  }
  const startRelation = (type: string) => {
    if (tabKind !== 'assembly' || readOnly) return
    // a relation tool pressed while the dialog is open changes its type
    if (relating) return relationDialogKeys()?.setType(type)
    if (relationOff !== null) return failText('Relation', relationOff)
    beginRelation({ type })
  }
  const editRelation = (id: string) => {
    if (readOnly || tabKind !== 'assembly') return
    if (mating) return failText('Relation', relating ? 'Finish or cancel the open relation first.' : 'Finish or cancel the open mate first.')
    if (dialog !== null) return failText('Relation', 'Finish or cancel the open dialog first')
    beginRelation({ relation: id })
  }
  const endRelation = (done: RelationDone) => {
    setRelStart(null)
    // an accepted relation keeps drawing as previewed until the revision it made has arrived
    if (done.accepted && done.view !== null && done.revision !== null) setRelHold({ view: done.view, until: done.revision })
  }
  const heldRelation = relHold !== null && (assembly.outputs?.revision ?? 0) < relHold.until ? relHold.view : null
  const held = mateHold !== null && (assembly.outputs?.revision ?? 0) < mateHold.until ? mateHold.view : null
  // the measurement of the selection (card F38), as the desktop shows it while nothing else owns picking: no feature, mate or
  // other dialog, no sketch open or opening. Asked of the tab on screen at the revision it draws.
  const measureTab = tabKind === 'studio' || tabKind === 'assembly' ? currentTab : null
  const measureRevision = tabKind === 'assembly' ? (assembly.outputs?.revision ?? null) : (studio?.revision ?? null)
  const measured = useMeasure(doc?.id ?? null, measureTab, measureRevision, picked.items, editing !== null || dialog !== null || mating || sketchHere || sketch.opening || picked.field)
  const measureLine = measured.pending ? null : (measured.measure?.line ?? null)
  const drawnAssembly = useMemo(() => {
    const view = mateView ?? held
    const rel = relView ?? heldRelation
    if (assembly.outputs === null || tabKind !== 'assembly') return assembly.outputs
    return view !== null ? previewOutputs(assembly.outputs, view) : rel !== null ? relationOutputs(assembly.outputs, rel) : assembly.outputs
  }, [assembly.outputs, mateView, held, relView, heldRelation, tabKind])
  const relationActions = {
    edit: (r: { id: string }) => editRelation(r.id),
    rename: (r: { id: string; name: string }) => setModal({ kind: 'renameRelation', id: r.id, name: r.name }),
    setSuppressed: (r: { id: string }, value: boolean) => void sendEach([suppressRelationEdit(r.id, value)], value ? 'Could not suppress the relation' : 'Could not unsuppress the relation'),
    remove: (r: { id: string }) => void sendEach([deleteRelationEdit(r.id)], 'Could not delete the relation'),
  }
  const mateActions = {
    edit: (m: { id: string }) => editMate(m.id),
    rename: (m: { id: string; name: string }) => setModal({ kind: 'renameMate', id: m.id, name: m.name }),
    setSuppressed: (m: { id: string }, value: boolean) => void sendEach([{ op: 'set_suppressed', mate: m.id, value }], value ? 'Could not suppress the mate' : 'Could not unsuppress the mate'),
    remove: (m: { id: string }) => void sendEach([{ op: 'delete_mates', ids: [m.id] }], 'Could not delete the mate'),
  }

  const add = async (kind: NewTabKind) => {
    if (kind === 'drawing') return setModal({ kind: 'newDrawing' })
    try {
      const r = await addTab(documentId, kind)
      store.setTabs(r.tabs)
      setSelected(r.tab.id)
    } catch (e) {
      fail('Could not add the tab', e)
    }
  }
  const rename = async (tab: TabInfo, newName: string): Promise<string | void> => {
    try {
      store.setTabs((await renameTab(documentId, tab.id, newName)).tabs)
      setModal(null)
    } catch (e) {
      return explainError(e, name)
    }
  }
  const remove = async (tab: TabInfo) => {
    setModal(null)
    try {
      store.setTabs((await deleteTab(documentId, tab.id)).tabs)
    } catch (e) {
      fail(`Could not delete "${tab.name}"`, e)
    }
  }
  /**
   * Send the server a picture of the 3D view for the Document's card on the home page (FS-78). Only when the view shows
   * the saved model: a picture of unsaved work would show what is not there if the work is then lost. The picture is
   * copied from the view at once; sending it may fail without anyone being told (the card keeps its last picture).
   */
  const sendPicture = (): Promise<void> =>
    // the card shows the Workspace as it is now, never a past state
    pastOf(documentId) !== null ? Promise.resolve() : snapshot()
      .then((png) => (png ? postThumbnail(documentId, png) : undefined))
      .catch(() => {})
  /** Save, then take in the new dirty marks at once (the socket tells everyone else). */
  const save = async (): Promise<boolean> => {
    setSaving(true)
    try {
      await saveDocument(documentId, client)
      void sendPicture()
      store.setTabs((await fetchDocumentTabs(documentId)).tabs)
      return true
    } catch (e) {
      fail('Could not save', e)
      return false
    } finally {
      setSaving(false)
    }
  }
  /** Close the Document on the server and go home. A server over one Document keeps it open (409): leave anyway. */
  const leave = async (discard = false, next?: { id: string; name: string }) => {
    setModal(null)
    // with nothing unsaved the view shows the saved model: its picture goes to the home page (a Document made before
    // pictures were kept gets its first one here). Sent before the close, while the Document is still open to this client
    // (hosted refuses it after) and so home lists it; waited for a moment at most.
    if (!dirty) await Promise.race([sendPicture(), new Promise((r) => setTimeout(r, PICTURE_WAIT_MS))])
    // our own close: the server's `closed` must not send the screen home early with a "closed on the server" notice
    store.leaving(documentId)
    try {
      // from a past state both sessions are closed: this one here, and the Workspace's below
      if (past !== null) {
        await closeSession(documentId, `@${past.at}`, client)
        await closeSession(documentId, baseWorkspace(documentId), client)
      } else await closeDocument(documentId, client, discard)
    } catch (e) {
      if (!(e instanceof ApiError && (e.status === 409 || e.status === 404))) {
        store.leaving(null)
        fail('Could not close the Document', e)
        return
      }
    }
    onLeave(next)
  }
  const back = (next?: { id: string; name: string }) => (dirty ? setModal({ kind: 'leave', next }) : void leave(false, next))
  // the Document as one .fsdoc file (card I11.10): Save Document archive…, Tablet's Download Document, and Open Document archive…, which
  // leaves this Document for the new one as the file explorer's Documents root does (the unsaved-changes question included)
  const archiveDownload = useDocumentDownload(client)
  const archiveOpen = useArchiveOpen((made) => back({ id: made.id, name: made.name }), mode === 'desktop')
  const downloadDocument = () => void archiveDownload.start({ id: documentId, name }, docReadOnly)
  const doTakeOver = async () => {
    setModal(null)
    try {
      await takeOver(documentId)
      store.watch(documentId, await fetchDocumentTabs(documentId))
      store.reload()
    } catch (e) {
      fail('Could not take over', e)
    }
  }

  const resizeLeft = useCallback((w: number) => {
    const next = clampLeftWidth(w, window.innerWidth)
    setLeftWidth(next)
    storeLeftWidth(next)
  }, [])
  // what the Desktop menus can run now; an item with no command here is shown disabled ("Desktop only for now")
  const currentInfo = tabs.find((t) => t.id === currentTab) ?? null
  const sectionControl = { on: viewState.section !== null, toggle: () => void tabView.toggleSection(), flip: () => tabView.flipSection() }
  const menuState: MenuState = {
    readOnly,
    readOnlyReason: readOnlyWhy,
    tabKind,
    sketchOpen: sketchHere,
    checks: { 'view.planes': anyPlaneShown(viewState, studio), 'view.section': viewState.section !== null, 'view.constraints': sketch.showConstraints, ...Object.fromEntries(FILTER_KEYS.map((k) => [`select.${k}`, viewState.select[k]])) },
  }
  const canUndo = studio?.canUndo === true && !edits.busy && !editingHere && !sketch.open
  const canRedo = studio?.canRedo === true && !edits.busy && !editingHere && !sketch.open
  // Undo and Redo, one each for the top bar, the Desktop toolbar and Ctrl+Z / Ctrl+Y: the open sketch's, else the Part Studio's
  const undoCmd = sketchHere ? { enabled: sketch.view?.canUndo === true || (sketch.tool === 'spline' && sketch.drawing > 0), run: () => sketchStore.undo() } : { enabled: canUndo, run: edits.undo }
  const redoCmd = sketchHere ? { enabled: sketch.view?.canRedo === true, run: () => sketchStore.redo() } : { enabled: canRedo, run: edits.redo }
  // Export (I11.9): the Document menu, both toolbars and the Tablet top bar open the dialog; a Part Studio's selected parts ride along
  const exportable = (tabKind === 'studio' || tabKind === 'assembly') && currentTab !== null && !sketchHere && !sketch.opening && editingHere === null && !mating
  const openExport = (format?: ExportFormat) => {
    if (!exportable || dialog !== null) return
    setCollapsed(false)
    setExporting({ tab: currentTab, format })
  }
  // The file explorer (I11.7): the Document menu's two imports and Component library, Ctrl+Shift+L, the Desktop toolbar's Import and the Tablet strip's Import
  const explorerBusy = dialog !== null || editingHere !== null || sketchHere || sketch.opening || mating
  const openExplorer = (mode: ExplorerMode) => {
    if (explorerBusy) return
    if (!desktop) setCollapsed(false)
    setExporting(null)
    setExploring(mode)
  }
  const insertedStep = (reply: StepInsertReply, said: string) => {
    store.setTabs(reply.tabs)
    setInsertNote(said)
    // the desktop fits the view after an insert: what came in may land outside it (FS-78)
    fitToInserted(reply.instances.map((i) => i.id))
  }
  const importedFile = (reply: ImportedTabs, newTab: boolean) => {
    if (reply.tabs !== null) store.setTabs(reply.tabs)
    if (reply.job !== undefined) setSavedNote(queuedText(reply.job.name))
    if (newTab) setSelected(reply.tab.id)
  }
  // A file dropped on the page (I11.8, planDrop says what each drop comes to): in Desktop mode STEP and BREP files on the view import
  // into new Part Studios one after the other, with the progress and Cancel over the view; everything else says why it did nothing.
  const [dropping, setDropping] = useState<UploadState | null>(null)
  const dropCtl = useRef<AbortController | null>(null)
  useEffect(() => () => dropCtl.current?.abort(), [])
  const importDropped = async (list: File[]) => {
    if (!doc || currentTab === null) return
    const ctl = new AbortController()
    dropCtl.current = ctl
    const asm = tabKind === 'assembly'
    let current = list[0]!
    try {
      const limit = await fetchUploadLimit()
      for (const f of list) {
        current = f
        setDropping({ name: f.name, sent: 0, total: f.size })
        const opts = { signal: ctl.signal, onProgress: (sent: number, total: number) => setDropping({ name: f.name, sent, total }) }
        if (asm) {
          const a = await insertDevice(doc.id, currentTab, f, { ...opts, limit })
          const said = insertedText(f.name, a.instances)
          insertedStep(a, said)
          setSavedNote(said)
          continue
        }
        const r = await importDevice(doc.id, currentTab, f, true, opts)
        importedFile(r, true)
      }
    } catch (x) {
      if (!(x instanceof DOMException && x.name === 'AbortError')) failText('Import', `${current.name}: ${importFailure(x)}`)
    } finally {
      if (dropCtl.current === ctl) dropCtl.current = null
      setDropping(null)
    }
  }
  useFileDrop(viewportEl, (files, onView) => {
    const blocked = readOnly
      ? 'This Document is open read-only here, so nothing can be imported.'
      : currentTab === null
        ? 'This Document has no tab to import into.'
        : explorerBusy
          ? 'Close the dialog or finish the sketch first, then drop the file again.'
          : dropCtl.current !== null
            ? 'A file is still uploading. Wait for it, or cancel it.'
            : null
    const plan = planDrop(files, { desktop, onView, blocked, assembly: tabKind === 'assembly' })
    if (plan.say !== null) failText('Import', plan.say)
    if (plan.import.length > 0) void importDropped(plan.import)
  })
  const selectedParts = tabKind === 'studio' && studio !== null ? [...new Set(picked.items.flatMap((i) => (i.kind === 'part' && i.part !== null ? [i.part] : [])))].flatMap((id) => studio.parts.filter((p) => p.id === id).map((p) => ({ id, name: p.name }))) : []
  // Insert (I10.1): the Assembly toolbar's Insert, the I key and the view menu's Insert parts… open or close the panel; it floats in Desktop mode and covers the column in Tablet mode
  const insertOpen = inserting !== null && inserting === currentTab && tabKind === 'assembly'
  const toggleInsert = () => {
    if (tabKind !== 'assembly' || currentTab === null || readOnly || mating) return
    if (insertOpen) return setInserting(null)
    setCollapsed(false)
    setExporting(null)
    setInsertNote(null)
    setInserting(currentTab)
  }
  const standardEdited = editStandard !== null && editStandard.tab === currentTab && tabKind === 'assembly' ? (assembly.outputs?.instances.find((i) => i.id === editStandard.id && i.standard !== undefined) ?? null) : null
  // FS-78: the left column on a phone held upright (Tablet mode). Something open in the column puts it back in the row
  // (layout.ts drawerState); that, and a sketch opening, shut the drawer, so the view has its width when they are done.
  const phone = !desktop && phoneUpright(width, height)
  const columnBusy = dialog !== null || editingHere !== null || (exporting !== null && exporting.tab === currentTab) || mating || insertOpen || standardEdited !== null || exploring !== null
  const drawer = drawerState(phone, drawerOpen, columnBusy)
  const shutDrawer = columnBusy || sketchHere
  if (shutDrawer !== drawerShut) {
    setDrawerShut(shutDrawer)
    if (shutDrawer) setDrawerOpen(false)
  }
  // the panel is whole inside the drawer (shut, the column is hidden and there is no rail); elsewhere it follows `collapsed`
  const panelCollapsed = phone ? false : collapsed
  const setPanelCollapsed = (next: boolean) => (phone ? setDrawerOpen(!next) : setCollapsed(next))

  // a feature a merge could not build: its tab, then its row, with the panel open. A timer, as each step sets state.
  const { reveal, setReveal } = workspaces
  useEffect(() => {
    if (reveal === null || !tabs.some((t) => t.id === reveal.tab)) return
    const step = () => {
      if (currentTab !== reveal.tab) return setSelected(reveal.tab)
      if (tabKind !== 'studio') return setReveal(null)
      if (studio === null) return
      if (reveal.feature === null || !studio.features.some((f) => f.id === reveal.feature)) return setReveal(null)
      if (selectedFeature !== reveal.feature) api.selectFeature(reveal.feature)
      if (panelCollapsed || (phone && drawer !== 'open')) setPanelCollapsed(false)
    }
    const timer = setTimeout(step, 0)
    return () => clearTimeout(timer)
  })
  const columnPx = drawer !== null ? drawerWidth(width) : phone ? columnWidth(width, false) : column
  const finishExport = (r: ExportResult | null) => {
    setExporting(null)
    setSavedNote(r !== null && r.root !== undefined ? `Saved ${r.name} to ${r.root}` : null)
    if (r !== null && r.skipped.length > 0) failText('Surface bodies left out', `${r.name} was saved without ${r.skipped.join(', ')}: an STL holds solid bodies only, and ${r.skipped.length === 1 ? 'this one is a surface' : 'these are surfaces'}.`)
  }
  const configurable = tabKind === 'studio' && studio !== null && !readOnly && !edits.busy && dialog === null && editingHere === null && !sketchHere && !sketch.opening
  // the Desktop feature toolbar's buttons that are not features: the ones the client has; the rest are disabled there
  const toolbarCommands = {
    undo: { run: undoCmd.run, enabled: !readOnly && undoCmd.enabled },
    redo: { run: redoCmd.run, enabled: !readOnly && redoCmd.enabled },
    section: { run: sectionControl.toggle, pressed: viewState.section !== null },
    fit: { run: () => void runViewCommand('fit') },
    iso: { run: () => void runViewCommand('iso') },
    export: { run: () => openExport(), enabled: exportable },
    import: { run: () => openExplorer('new') },
    configs: { run: () => currentTab !== null && setConfiguring(currentTab), enabled: configurable },
  }
  // the Desktop sketch toolbar: what a tool button does is what the tablet strip's does (a Constrain tool is tool-first)
  // Insert DXF/SVG (card I3.10): the device's picker, then the file goes to the open sketch
  const sketchImport = useSketchImport(sketchHere && !readOnly && doc !== null && currentTab !== null ? { document: doc.id, tab: currentTab, client } : null)
  const askCancelSketch = () => (sketch.view?.canUndo ? setModal({ kind: 'discard' }) : sketchStore.cancel())
  const constructing = constructionPressed(sketch)
  const sketchCommands = sketchRowCommands({
    active: constraintState.picking ?? (dimensionOn ? 'dimension' : sketch.tool === 'dimension' ? 'select' : sketch.tool),
    drawing: sketch.drawing > 0,
    canUndo: undoCmd.enabled,
    canRedo: redoCmd.enabled,
    constructing: constructing,
    onTool: (id) => {
      if (isConstrainTool(id) && constraints.getState().picking === id) return constraints.leave()
      sketchStore.chooseTool(isConstrainTool(id) ? 'select' : id)
      if (isConstrainTool(id)) constraints.choose(id)
    },
    onUndo: undoCmd.run,
    onRedo: redoCmd.run,
    onDelete: () => runSketchTool(sketchStore, 'delete'),
    onConstruct: () => runSketchTool(sketchStore, 'construct'),
    onNormalTo: () => sketchStore.normalTo(),
    onFit: () => void runViewCommand('fit'),
    onFinish: () => sketchStore.commit(),
    onInsertFile: () => sketchImport.pick(),
  })
  const visibilityKeys = visibilityCommands({
    tabKind,
    readOnly,
    sketchOpen: sketchHere,
    dialogOpen: editingHere !== null,
    view: tabView,
    selection,
    studio,
    assembly: assembly.outputs,
    selectedFeature,
    send: (edit) => (currentTab === null ? Promise.reject(new Error('no tab')) : store.edit(currentTab, edit)),
    fail,
  })
  const assemblyTools = assemblyCommands({
    openExport: () => openExport(),
    insertOpen,
    toggleInsert,
    types: assemblyTypes,
    instances: assembly.outputs?.instances ?? [],
    selected: instancesOf(picked.items),
    readOnly,
    readOnlyReason: readOnlyWhy,
    undo: assembly.edits.undo,
    redo: assembly.edits.redo,
    setFixedAll: assembly.edits.setFixedAll,
    addOriginConnector: assembly.edits.addOriginConnector,
    view: (c) => void runViewCommand(c),
    say: failText,
    mateType: mateOpen ? (mateView?.type ?? ('type' in mateStart.what ? mateStart.what.type : null)) : null,
    mateOff: mateOpen ? null : relating ? 'Finish or cancel the open relation first' : mateOff,
    startMate,
    relationType: relating ? (relView?.type ?? ('type' in relStart.what ? relStart.what.type : null)) : null,
    relationOff: relating ? null : relationOff,
    startRelation,
  })
  // Desktop mode's right-click menus (card I9.10): the desktop opens none while a dialog, a sketch's start or a tool has the window
  const sendEach = async (edits: readonly Record<string, unknown>[], title: string): Promise<void> => {
    try {
      for (const e of edits) await store.edit(currentTab!, e)
    } catch (e) {
      fail(title, e)
    }
  }
  const askDeleteInstance = (id: string) => {
    const label = assembly.outputs?.instances.find((i) => i.id === id)?.name ?? 'the instance'
    setModal({ kind: 'confirm', title: `Delete "${label}"?`, text: 'The instance and its mates are removed from the Assembly.', label: 'Delete', run: () => void assembly.edits.deleteInstance(id) })
  }
  const openInstanceMenu = (inst: InstanceEntry, x: number, y: number) => {
    selection.set([instanceItem(inst.id, inst.part)])
    const e = assembly.edits
    context.open({
      x,
      y,
      label: `${inst.name} menu`,
      ...instanceMenu(inst, {
        busy: e.busy || e.disabled,
        actions: {
          rename: () => setModal({ kind: 'renameInstance', id: inst.id, name: inst.name }),
          setFixed: (fixed) => e.setFixed(inst.id, fixed),
          setHidden: (hidden) => e.setHidden(inst.id, hidden),
          isolate: () => void tabView.toggleIsolate([inst.id]),
          addConnector: () => void e.addOriginConnector(inst.id),
          // the gizmo shows on the one free instance that is selected; the menu selects it and says why when it cannot
          move: () => (inst.fixed ? failText('Move', `${inst.name} is fixed. Free it first, then move it.`) : inst.hidden ? failText('Move', `${inst.name} is hidden. Show it first, then move it.`) : undefined),
          remove: () => askDeleteInstance(inst.id),
        },
      }),
    })
  }
  const onAssemblyContext = (e: ViewContextEvent) => {
    const out = assembly.outputs
    if (tabKind !== 'assembly' || out === null || dialog !== null || mating) return
    const under = e.hit !== null && (e.hit.kind === 'face' || e.hit.kind === 'edge') ? e.hit.instance : undefined
    const inst = under === undefined ? undefined : out.instances.find((i) => i.id === under)
    if (inst !== undefined) return openInstanceMenu(inst, e.x, e.y)
    context.open({
      x: e.x,
      y: e.y,
      label: 'View menu',
      ...assemblyViewMenu({
        anyHidden: out.instances.some((i) => i.hidden),
        readOnly,
        insert: toggleInsert,
        fit: () => void runViewCommand('fit'),
        view: (n) => void runViewCommand(n),
        showAll: () => void visibilityKeys['view.showAll']!(),
      }),
    })
  }
  const onStudioContext = (e: ViewContextEvent) => {
    if (tabKind !== 'studio' || studio === null) return
    if (e.sketch) {
      if (!sketchHere) return
      return context.open({ x: e.x, y: e.y, label: 'Sketch menu', ...sketchViewMenu({ normalTo: () => sketchStore.normalTo(), finish: () => sketchStore.commit(), cancel: askCancelSketch }) })
    }
    if (sketch.open || sketch.opening || editingHere !== null || dialog !== null) return
    const hit = e.hit
    const part = hit !== null && (hit.kind === 'face' || hit.kind === 'edge') ? hit.part : null
    // the parts the menu acts on: the selection when it holds the one under the pointer, else that one
    const selected = [...new Set(picked.items.flatMap((i) => (i.part !== null && (i.kind === 'face' || i.kind === 'edge' || i.kind === 'part' || i.kind === 'vertex') ? [i.part] : [])))]
    const ids = part === null ? [] : selected.includes(part) && selected.length > 1 ? selected : [part]
    const parts = ids.flatMap((id) => studio.parts.filter((p) => p.id === id).map((p) => ({ id, hidden: p.hidden })))
    const key = hit !== null && (hit.kind === 'plane' || hit.kind === 'axis') ? hit.key : null
    context.open({
      x: e.x,
      y: e.y,
      label: 'View menu',
      ...studioViewMenu({
        kind: hit?.kind ?? null,
        parts,
        anyHidden: studio.parts.some((p) => p.hidden),
        partCount: studio.parts.length,
        readOnly,
        actions: {
          newSketch: hit === null ? undefined : () => beginSketch([itemOf(hit)]),
          normalTo: hit === null ? undefined : () => void viewOnScreen()?.normalKey?.(itemOf(hit)),
          setPartsHidden: (list, hidden) => void sendEach(list.map((p) => ({ op: 'set_part_override', part: p, hidden })), hidden ? 'Could not hide the parts' : 'Could not show the parts'),
          isolate: (list) => void tabView.toggleIsolate(list),
          selectPart: (id) => selection.set([partItem(id)]),
          deletePart: (id) => startTool('delete_part', [{ part: id, kind: 'part' }]),
          editSketch: () => {
            const f = hit === null ? undefined : studio.features.find((x) => x.id === hit.part)
            if (f !== undefined) startEdit(f)
          },
          hideSketch: () => hit !== null && hit.part !== null && edits.setFeatureHidden(hit.part, true),
          // the default planes are the tab's view state; a plane or axis a person made has an eye on the server
          hidePlane: () => {
            if (key === null) return
            if (key in studio.planes) edits.setFeatureHidden(key, true)
            else if (!viewState.hiddenPlanes.includes(key)) tabView.toggleDefaultPlane(key)
          },
          hideAxis: () => key !== null && key in studio.axes && edits.setFeatureHidden(key, true),
          showAll: () => void visibilityKeys['view.showAll']!(),
          fit: () => void runViewCommand('fit'),
          view: (n) => void runViewCommand(n),
        },
      }),
    })
  }
  const onAssemblyRowContext = (t: { kind: 'instance'; instance: InstanceEntry } | { kind: 'mate'; mate: MateEntry } | { kind: 'relation'; relation: RelationEntry }, x: number, y: number) => {
    if (dialog !== null || mating) return
    if (t.kind === 'instance') return openInstanceMenu(t.instance, x, y)
    const e = assembly.edits
    if (t.kind === 'relation') {
      const r = t.relation
      return context.open({ x, y, label: 'Relation menu', ...relationMenu(assembly.outputs?.errors[r.id] ?? r.error ?? undefined, { busy: e.busy || e.disabled, suppressed: r.suppressed, actions: { edit: () => relationActions.edit(r), rename: () => relationActions.rename(r), setSuppressed: (v) => relationActions.setSuppressed(r, v), remove: () => relationActions.remove(r) } }) })
    }
    context.open({ x, y, label: 'Mate menu', ...mateMenu(t.mate, assembly.outputs?.errors[t.mate.id], { busy: e.busy || e.disabled, actions: { edit: () => mateActions.edit(t.mate), rename: () => mateActions.rename(t.mate), setSuppressed: (v) => mateActions.setSuppressed(t.mate, v), remove: () => mateActions.remove(t.mate) } }) })
  }
  const commands: Commands = {
    'view.planes': () => void visibilityKeys['view.planes']!(),
    ...Object.fromEntries(FILTER_KEYS.map((k) => [`select.${k}`, () => tabView.toggleSelect(k)])),
    'select.reset': () => tabView.resetSelect(),
    'view.showAll': () => void visibilityKeys['view.showAll']!(),
    'view.constraints': () => sketchStore.setShowConstraints(!sketchStore.getState().showConstraints),
    'document.cancelSketch': askCancelSketch,
    'document.newStudio': () => void add('studio'),
    'document.newAssembly': () => void add('assembly'),
    // the client has no open and closed tabs: closing a tab takes it out of the Document, so it asks as Delete does
    'document.closeTab': () => currentInfo !== null && setModal({ kind: 'delete', tab: currentInfo }),
    'document.save': () => void save(),
    'document.saveArchive': downloadDocument,
    ...(archiveOpen.supported === true ? { 'document.openArchive': archiveOpen.pick } : {}),
    ...Object.fromEntries(RELATION_IDS.map((id) => [`document.relation.${id}`, () => startRelation(id)])),
    'document.shortcuts': () => setModal({ kind: 'shortcuts' }),
    'document.open': () => back(),
    'document.importNew': () => openExplorer('new'),
    'document.importInto': () => openExplorer('add'),
    'document.library': () => openExplorer('browse'),
    'document.exportStep': () => openExport('step'),
    'document.exportStl': () => openExport('stl'),
    ...Object.fromEntries(STANDARD_VIEW_ITEMS.map(([v]) => [`view.${v}`, () => void runViewCommand(v)])),
    'view.fit': () => void runViewCommand('fit'),
    'view.section': sectionControl.toggle,
    'view.sectionFlip': sectionControl.flip,
  }

  // what a tool button of a Part Studio does and whether it can: Sketch asks the server for nothing, Canvas needs a writable studio and a picked image first (card I12.5)
  const studioToolState = (id: string) => (readOnly ? 'off' : id === 'sketch' ? 'ok' : id === 'canvas' ? (tabKind === 'studio' ? 'ok' : 'off') : stateOf(toolTypes, id))
  const runTool = (id: string) => {
    if (id === 'sketch') return beginSketch()
    if (id !== 'canvas') return startTool(id)
    if (editing === null && dialog === null && !sketch.open && !sketch.opening) canvasImage.pick()
  }
  // Desktop mode's keys, routed as the desktop routes them (desktopKeys.ts), from what is on screen now
  const runMenu = (command: string): boolean => {
    const item = MENU_BAR.flatMap((m) => m.entries).find((e): e is MenuItem => e.kind !== 'separator' && e.command === command)
    if (item === undefined || !isRunnable(item, commands, menuState)) return false
    commands[command]!()
    return true
  }
  // the Search tools palette lists the toolbar on screen (the same wiring as the row drawn below) and the menus
  const paletteEnv: PaletteEnv = sketchHere
    ? { workspace: 'sketch', layout: DESKTOP_SKETCH_TOOLBAR, stateOf: () => 'ok', commands: sketchCommands, onStart: () => {}, assemblyTypes, menuCommands: commands, menuState }
    : tabKind === 'assembly'
      ? { workspace: 'assembly', layout: ASSEMBLY_TOOLBAR, stateOf: () => 'off', commands: assemblyTools, onStart: () => {}, assemblyTypes, menuCommands: commands, menuState }
      : tabKind === 'studio'
        ? {
            workspace: 'studio',
            layout: DESKTOP_TOOLBAR,
            stateOf: studioToolState,
            commands: toolbarCommands,
            busy: editing !== null || dialog !== null || sketch.open || sketch.opening,
            onStart: runTool,
            assemblyTypes,
            menuCommands: commands,
            menuState,
          }
        : { workspace: null, layout: null, stateOf: () => 'off', commands: {}, onStart: () => {}, assemblyTypes, menuCommands: commands, menuState }
  const featureNow = selectedFeature === null ? null : (studio?.features.find((f) => f.id === selectedFeature) ?? null)
  useEffect(() => {
    keys.current = {
      mode,
      desktop: desktopCommands({
        readOnly,
        tabKind,
        sketch: sketchHere ? sketchStore : null,
        constraints,
        dialog: () => (editingHere !== null ? featureDialogKeys() : mateOpen ? mateDialogKeys() : relating ? relationDialogKeys() : null),
        closeArea: dialog !== null ? () => setDialog(null) : mating ? () => (mateOpen ? setMateStart(null) : setRelStart(null)) : exporting !== null ? () => setExporting(null) : exploring !== null ? () => setExploring(null) : insertOpen ? () => setInserting(null) : standardEdited !== null ? () => setEditStandard(null) : null,
        modalOpen: modal !== null,
        selection,
        selectedFeature: featureNow && { id: featureNow.id, name: featureNow.name },
        selectedInstance: tabKind === 'assembly' ? selectedInstance(picked.items) : null,
        runMenu,
        openPalette: () => setPaletteOpen(true),
        undo: undoCmd,
        redo: redoCmd,
        assemblyUndo: assembly.edits.undo,
        assemblyRedo: assembly.edits.redo,
        toggleInsert,
        startMate,
        beginSketch: () => beginSketch(),
        startTool: (type) => startTool(type),
        featureFromSketch: (type) => {
          afterSketch.current = { type, feature: sketch.view?.feature ?? null, known: new Set(studio?.sketches.map((k) => k.id) ?? []) }
          sketchStore.commit()
        },
        leaveSketch: () => (sketch.view?.canUndo ? setModal({ kind: 'discard' }) : sketchStore.cancel()),
        deleteFeature: (f) =>
          setModal({ kind: 'confirm', title: `Delete "${f.name}"?`, text: 'The feature is removed from the Part Studio.', label: 'Delete', run: () => void edits.deleteFeature(f.id) }),
        deleteInstance: (id) => {
          const name = assembly.outputs?.instances.find((i) => i.id === id)?.name ?? 'the instance'
          setModal({ kind: 'confirm', title: `Delete "${name}"?`, text: 'The instance and its mates are removed from the Assembly.', label: 'Delete', run: () => void assembly.edits.deleteInstance(id) })
        },
        clearFeature: () => setPickedFeature(null),
        view: viewOnScreen,
        visibility: visibilityKeys,
      }),
    }
  })

  // another state or Workspace cannot be opened over something half done
  const stateBlocked = editing !== null || dialog !== null || mating || sketch.open || sketch.opening ? 'Finish or cancel what is open to look at another state.' : null
  return (
    <ShellContext.Provider value={api}>
      <DialogHost value={viewportEl}>
      <div className="shell" style={tokenVars()} data-testid="shell" data-mode={mode} data-phone={phone ? 'upright' : undefined}>
        <TopBar
          store={store}
          currentTab={currentTab}
          readOnly={docReadOnly}
          saving={saving}
          canUndo={undoCmd.enabled}
          canRedo={redoCmd.enabled}
          onUndo={undoCmd.run}
          onRedo={redoCmd.run}
          debugOpen={debug.open}
          onSelectTab={setSelected}
          onAddTab={(kind) => void add(kind)}
          onRenameTab={(tab) => setModal({ kind: 'rename', tab })}
          onDeleteTab={(tab) => setModal({ kind: 'delete', tab })}
          onBack={() => back()}
          onSave={() => void save()}
          onExport={() => openExport()}
          onDownload={past === null ? downloadDocument : undefined}
          versions={me === null ? undefined : { open: versions.open, toggle: () => versions.setOpen(!versions.open) }}
          workspace={me === null ? undefined : { name: workspaces.current, open: workspaces.show }}
          canExport={exportable}
          onToggleDebug={debug.toggle}
          updates={<LinkUpdates api={linkUpdates} tabs={tabs} canUpdate={!docReadOnly} />}
          onShare={me !== null && canShare(role) ? () => setSharing(true) : undefined}
          readOnlyReason={docReadOnly ? readOnlyWhy : undefined}
          configs={studio !== null && studio.configNames.length > 0 ? { names: studio.configNames, active: studio.activeConfig, disabled: readOnly || edits.busy || editingHere !== null || sketch.open, pick: edits.setActiveConfig } : undefined}
          menu={{ commands, state: menuState }}
          palette={{ open: paletteOpen, toggle: () => setPaletteOpen((o) => !o), shortcuts: () => setModal({ kind: 'shortcuts' }) }}
          narrow={width < NARROW_BELOW}
          compact={width < COMPACT_BELOW}
          panel={phone ? { open: drawer === 'open', disabled: drawer === null, toggle: () => setDrawerOpen((o) => !o) } : undefined}
        />
        {me !== null && <WorkspacePicker api={workspaces} viewOnly={viewOnly} blocked={stateBlocked} />}
        {savedNote !== null && <SavedNote text={savedNote} onDismiss={dismissSaved} />}
        {dropping !== null && (
          <div className="export-saved up-note" data-testid="drop-upload">
            <UploadProgress upload={dropping} onCancel={() => dropCtl.current?.abort()} />
          </div>
        )}
        {past !== null ? (
          <PastBanner past={past} busy={versions.busy} onBack={() => void versions.back()} />
        ) : viewOnly ? (
          <ViewOnlyBanner name={name} />
        ) : (
          lockReadOnly && <ReadOnlyBanner name={name} holder={holder} onTakeOver={() => setModal({ kind: 'takeover' })} />
        )}
        {loadError !== null && <LoadErrorBanner {...loadError} />}
        <ClaimPrompts store={claims} nameOf={claimNames} />
        <ClaimNotices store={claims} nameOf={claimNames} />
        {sketchHere && desktop ? (
          <DesktopToolbar strip="sketch" layout={DESKTOP_SKETCH_TOOLBAR} stateOf={() => 'ok'} commands={sketchCommands} onStart={() => {}} />
        ) : sketchHere ? (
          <ToolStrip
            strip="sketch"
            defs={SKETCH_STRIP}
            stateOf={(id) => (isConstrainTool(id) ? 'ok' : sketchToolState(id))}
            marked={(id) => isConstrainTool(id) && constraints.fits(id)}
            width={width}
            toggled={(id) => (id === 'construct' ? constructing : undefined)}
            active={constraintState.picking ?? (dimensionOn ? 'dimension' : stripActive(sketch.tool === 'dimension' ? 'select' : sketch.tool))}
            onStart={(id) => {
              // Delete and Construct act on the selection and change no tool; a Constrain tool acts on it at once when it fits,
              // and otherwise waits for picks with Select on (the desktop's flow)
              if (id === 'delete' || id === 'construct') return runSketchTool(sketchStore, id)
              if (id === 'insert_file') return sketchImport.pick()
              if (isConstrainTool(id) && constraints.getState().picking === id) return constraints.leave()
              sketchStore.chooseTool(isConstrainTool(id) ? 'select' : id)
              if (isConstrainTool(id)) constraints.choose(id)
            }}
            trailing={
              <SketchBar
                nav={sketch.nav}
                onNav={(n) => sketchStore.setNav(n)}
                onNormalTo={() => sketchStore.normalTo()}
                onCancel={() => (sketch.view?.canUndo ? setModal({ kind: 'discard' }) : sketchStore.cancel())}
                onDone={() => sketchStore.commit()}
              />
            }
          />
        ) : tabKind === 'drawing' ? (
          <DrawingStrip tools={drawingTools} width={width} disabled={readOnly || dialog !== null} />
        ) : tabKind === 'assembly' ? (
          desktop ? (
            <DesktopToolbar layout={ASSEMBLY_TOOLBAR} strip="assembly" stateOf={() => 'off'} commands={assemblyTools} onStart={() => {}} />
          ) : (
            <ToolStrip
              strip="assembly"
              defs={assemblyStrip(assemblyTypes)}
              stateOf={(id) => assemblyToolState(id, assemblyTools)}
              note={(id) => (assemblyTools[id]?.enabled === false ? assemblyTools[id]?.note : undefined)}
              toggled={(id) => assemblyTools[id]?.pressed}
              width={width}
              onStart={(id) => assemblyTools[id]?.run()}
            />
          )
        ) : desktop && tabKind === 'studio' ? (
          <DesktopToolbar
            layout={DESKTOP_TOOLBAR}
            stateOf={studioToolState}
            commands={toolbarCommands}
            busy={editing !== null || dialog !== null || sketch.open || sketch.opening}
            onStart={runTool}
            offNote={readOnly ? readOnlyWhy : undefined}
          />
        ) : (
          <ToolStrip
            strip="feature"
            defs={FEATURE_STRIP}
            stateOf={(id) => (readOnly ? 'off' : id === 'import' && tabKind === 'studio' ? 'ok' : id === 'configs' ? (configurable ? 'ok' : 'off') : studioToolState(id))}
            disabled={tabKind !== 'studio' || editing !== null || dialog !== null || sketch.open || sketch.opening || readOnly}
            note={readOnly ? () => readOnlyWhy : undefined}
            width={width}
            onStart={(id) => (id === 'import' ? openExplorer('add') : id === 'configs' ? toolbarCommands.configs.run() : runTool(id))}
          />
        )}
        <div className="shell-main">
          {/* a tap beside the open drawer shuts it */}
          {drawer === 'open' && <div className="drawer-scrim" data-testid="drawer-scrim" onClick={() => setDrawerOpen(false)} />}
          <div className="left-column" data-region="left-column" data-testid="left-column" data-drawer={drawer ?? undefined} hidden={drawer === 'closed'} style={{ width: columnPx }}>
            {tabKind === 'assembly' ? (
              <AssemblyPanel
                collapsed={panelCollapsed}
                locked={dialog !== null || mating}
                outputs={assembly.outputs}
                failed={assembly.loadError !== null}
                selected={selectedInstance(picked.items)}
                edits={assembly.edits}
                mates={mateActions}
                relations={relationActions}
                onMate={relating ? (m) => relationDialogKeys()?.pickMate(m.id) : undefined}
                onSelect={(i) => selection.set([instanceItem(i.id, i.part)])}
                onEditStandard={
                  readOnly || mating || dialog !== null || currentTab === null
                    ? undefined
                    : (i) => {
                        setInserting(null)
                        setEditStandard({ tab: currentTab, id: i.id })
                      }
                }
                // a connector row (FS-78): one end of the mate being made, else its instance, as the desktop's list does
                onConnector={(i, c) => (mateOpen ? selection.commit(connectorItem(i.id, c.id)) : selection.set([instanceItem(i.id, i.part)]))}
                onContext={onAssemblyRowContext}
                onCollapsedChange={setPanelCollapsed}
              />
            ) : (
            <FeaturePanel
              collapsed={panelCollapsed}
              locked={dialog !== null || editingHere !== null}
              tabKind={tabKind}
              outputs={studio}
              failed={studioError !== null}
              selected={selectedFeature}
              selectedPart={selectedPart}
              outdated={linkUpdates.outdated(currentTab)}
              edits={panelEdits}
              onEdit={studio !== null && !editingHere && dialog === null && !sketch.open ? startEdit : undefined}
              onSelect={api.selectFeature}
              reveal={reveal !== null && reveal.tab === currentTab ? reveal.feature : null}
              onRevealed={() => setReveal(null)}
              onSelectPart={api.selectPart}
              selectedParts={selectedPartIds}
              onSelectParts={(ids) => selection.set(ids.map(partItem))}
              onCollapsedChange={setPanelCollapsed}
              // both modes: a touch user had no way to hide the default planes without these rows' eyes (FS-78)
              origin={{
                hidden: new Set(viewState.hiddenPlanes),
                toggle: tabView.toggleDefaultPlane,
                // a click on Top, Front or Right acts as a click on the plane in the view (FS-78)
                pick: (n) => selection.listPick(planeItem(n)),
                selected: new Set(picked.items.flatMap((i) => (i.kind === 'plane' && i.key !== null ? [i.key] : []))),
              }}
              claims={claimBadges}
              after={currentTab !== null ? <ImportJobRows store={store} doc={documentId} tab={currentTab} /> : undefined}
              partActions={desktop ? { isolate: (id) => void tabView.toggleIsolate([id]), remove: (id) => startTool('delete_part', [{ part: id, kind: 'part' }]) } : undefined}
            />
            )}
            {editingHere && doc && (
              <FeatureDialog
                key={`${editingHere.tab}:${editingHere.create?.type ?? editingHere.id}`}
                store={store}
                documentId={doc.id}
                documentName={name}
                tab={editingHere.tab}
                feature={editingHere}
                create={editingHere.create}
                variables={variables}
                selection={selection}
                outputs={drawn}
                base={base}
                revision={studio?.revision ?? null}
                onPreview={(p) => setPreview(p === null ? null : { ...p, feature: editingHere.id, tab: editingHere.tab })}
                onBase={setDialogBase}
                onDone={endEdit}
                onClaimed={(b) => claims.noteClaimed(b)}
              />
            )}
            {configuring !== null && configuring === currentTab && studio !== null && (
              <ConfigTable
                key={configuring}
                configs={studio.configs}
                active={studio.activeConfig}
                features={studio.features}
                variables={variables}
                onAccept={(edit) => {
                  setConfiguring(null)
                  void edits.setConfigs(edit)
                }}
                onCancel={() => setConfiguring(null)}
              />
            )}
            {exporting !== null && exporting.tab === currentTab && doc && (tabKind === 'studio' || tabKind === 'assembly') && (
              <ExportDialog
                key={`${exporting.tab}:${exporting.format ?? ''}`}
                documentId={doc.id}
                tab={exporting.tab}
                tabKind={tabKind}
                tabName={tabs.find((t) => t.id === exporting.tab)?.name ?? ''}
                format={exporting.format}
                selected={selectedParts}
                partCount={studio?.parts.length ?? 0}
                onDone={finishExport}
              />
            )}
            {mating && mateStart !== null && doc && (
              <MateDialog
                key={mateStart.seq}
                store={store}
                documentId={doc.id}
                documentName={name}
                tab={mateStart.tab}
                start={mateStart}
                types={assemblyTypes}
                outputs={assembly.outputs}
                selection={selection}
                onView={setMateView}
                onDone={endMate}
              />
            )}
            {relating && relStart !== null && doc && (
              <RelationDialog
                key={relStart.seq}
                store={store}
                documentId={doc.id}
                documentName={name}
                tab={relStart.tab}
                start={relStart}
                types={assemblyTypes}
                outputs={assembly.outputs}
                selection={selection}
                onView={setRelView}
                onDone={endRelation}
              />
            )}
            {insertOpen && exploring === null && doc && (
              <InsertPanel
                key={inserting}
                store={store}
                documentId={doc.id}
                tabs={tabs}
                tab={inserting}
                onLibrary={() => openExplorer('add')}
                onInserted={insertedStep}
                note={insertNote}
                edits={assembly.edits}
                selection={selection}
                onClose={() => setInserting(null)}
              />
            )}
            {standardEdited !== null && !insertOpen && exploring === null && doc && (
              <StandardEdit
                key={standardEdited.id}
                store={store}
                documentId={doc.id}
                documentName={name}
                tab={editStandard!.tab}
                instance={standardEdited}
                disabled={assembly.edits.disabled || assembly.edits.busy}
                onClose={() => setEditStandard(null)}
              />
            )}
            {exploring !== null && doc && (
              <Explorer
                mode={exploring}
                placement={desktop ? 'float' : 'column'}
                uiMode={mode}
                target={{ document: doc.id, tab: currentTab, studio: tabKind === 'studio' && !sketchHere && editingHere === null, assembly: tabKind === 'assembly', readOnly, readOnlyReason: readOnlyWhy }}
                currentDocument={doc.id}
                onOpenDocument={(row) => {
                  setExploring(null)
                  back({ id: row.id, name: row.name })
                }}
                onImported={importedFile}
                onInserted={insertedStep}
                onClose={() => setExploring(null)}
              />
            )}
            {dialog && (
              <DialogArea title={dialog.title} onClose={() => setDialog(null)} actions={dialog.actions}>
                {dialog.content}
              </DialogArea>
            )}
          </div>
          {desktop && !collapsed && <Splitter width={column} onResize={resizeLeft} />}
          {/* data-dialog-base: the view draws an open dialog's base model, the one its picks resolve against (a test hook) */}
          <div className="shell-viewport" ref={setViewportEl} data-region="viewport" data-testid="shell-viewport" data-dialog-base={base !== null ? '' : undefined}>
            {tabKind === 'variables' ? (
              <StudioTable outputs={variableStudio} store={store} tab={currentTab} />
            ) : tabKind === 'drawing' ? (
              <SheetView outputs={drawingOutputs} tools={drawingTools} send={sendDrawingEdit} />
            ) : tabKind === 'assembly' ? (
              <AssemblyViewport outputs={drawnAssembly} selection={selection} drag={mating ? undefined : assembly.edits.drag} visibility={viewState} section={sectionControl} measureLine={measureLine} onContext={onAssemblyContext} />
            ) : (
              <StudioViewport
                outputs={drawn}
                meshes={studioMeshes}
                preview={look}
                selection={selection}
                tabKind={tabKind}
                sketch={sketchHere ? sketchStore : null}
                visibility={viewState}
                section={sectionControl}
                images={canvasImages}
                measureLine={measureLine}
                onContext={onStudioContext}
                others={othersHere}
              />
            )}
            {sketchHere && <SketchViewOptions store={sketchStore} />}
            {tabKind === 'studio' && studio !== null && <PartsLoading feed={studioMeshes} />}
            {tabKind === 'assembly' && assembly.outputs !== null && <PartsLoading feed={assembly.meshes} />}
            <WatchView store={claims} nameOf={claimNames} />
            {tabKind !== 'variables' && tabKind !== 'drawing' && (
              <div className="chip-slot" data-testid="chip-slot" data-region="selection-chip">
                {sketchHere ? <SketchChip store={sketchStore} /> : <SelectionChip store={selection} />}
                {sketchHere && <ConstraintNote store={constraints} />}
                {sketchHere && <ConstraintHint store={constraints} sketch={sketchStore} />}
                {sketchHere && <DimensionHint tool={dimension} />}
                {sketchHere && <EditHint tool={edit} />}
                {sketchHere && <OffsetHint tool={offset} />}
                {sketchHere && <ExtendHint tool={extend} />}
                {sketchHere && <TextHint tool={text} />}
                {sketchHere && <CopyHint tool={copy} />}
              </div>
            )}
            {tabKind === 'studio' && !phone && <VariablesPanel outputs={studio} lifted={sketchHere} />}
            {tabKind === 'drawing' && currentTab !== null && <DrawingMenu documentId={documentId} tab={currentTab} tabName={tabs.find((t) => t.id === currentTab)?.name ?? ''} onError={failText} />}
            {measured.measure !== null && <MeasureReadout measure={measured.measure} pending={measured.pending} />}
          </div>
          {me !== null && versions.open && (
            <VersionsPanel
              api={versions}
              viewOnly={viewOnly}
              blocked={stateBlocked}
              onBranch={workspaces.startCreate}
            />
          )}
        </div>
        {desktop && (
          <TabBar
            tabs={tabs}
            currentTab={currentTab}
            readOnly={docReadOnly}
            readOnlyReason={readOnlyWhy}
            onSelect={setSelected}
            onAdd={(kind) => void add(kind)}
            onRename={(tab) => setModal({ kind: 'rename', tab })}
            onDelete={(tab) => setModal({ kind: 'delete', tab })}
            strip={{ documentName: name, commands, state: menuState }}
            marks={tabPresence}
          />
        )}
        {debug.open && <DebugPopover store={store} version={version} />}
        {context.node}
        {desktop && paletteOpen && <Palette entries={paletteEntries(paletteEnv)} anchor={viewportEl} onClose={() => setPaletteOpen(false)} />}
        {modal?.kind === 'shortcuts' && <Shortcuts onClose={closeModal} />}
        {modal?.kind === 'newDrawing' && (
          <NewDrawing
            store={store}
            documentId={documentId}
            tabs={tabs}
            onCancel={closeModal}
            onCreate={async (req) => {
              try {
                const r = await createDrawing(documentId, client, req)
                store.setTabs(r.tabs)
                setSelected(r.tab.id)
                setModal(null)
              } catch (e) {
                return explainError(e, name)
              }
            }}
          />
        )}
        {modal?.kind === 'rename' && (
          <TextPrompt
            title="Rename tab"
            label="Name"
            initial={modal.tab.name}
            confirmLabel="Rename"
            onSubmit={(value) => rename(modal.tab, value)}
            onCancel={closeModal}
          />
        )}
        {modal?.kind === 'renameInstance' && (
          <TextPrompt
            title="Rename instance"
            label="Name"
            initial={modal.name}
            confirmLabel="Rename"
            onSubmit={async (value) => {
              const problem = await assembly.edits.rename(modal.id, value)
              if (typeof problem === 'string') return problem
              setModal(null)
            }}
            onCancel={closeModal}
          />
        )}
        {modal?.kind === 'renameMate' && (
          <TextPrompt
            title="Rename mate"
            label="Name"
            initial={modal.name}
            confirmLabel="Rename"
            onSubmit={async (value) => {
              const problem = await assembly.edits.rename(modal.id, value)
              if (typeof problem === 'string') return problem
              setModal(null)
            }}
            onCancel={closeModal}
          />
        )}
        {modal?.kind === 'renameRelation' && (
          <TextPrompt
            title="Rename relation"
            label="Name"
            initial={modal.name}
            confirmLabel="Rename"
            onSubmit={async (value) => {
              try {
                await renameRelation(doc!.id, currentTab!, store.getState().client, modal.id, value)
              } catch (e) {
                return explainError(e, name)
              }
              setModal(null)
            }}
            onCancel={closeModal}
          />
        )}
        {modal?.kind === 'delete' && (
          <ConfirmDialog
            title={`Delete "${modal.tab.name}"?`}
            message="The tab and everything in it is removed from the Document."
            confirm={{ label: 'Delete', danger: true }}
            onConfirm={() => void remove(modal.tab)}
            onCancel={closeModal}
          />
        )}
        {archiveDownload.element}
        {archiveOpen.element}
        {canvasImage.element}
        {sketchImport.element}
        {modal?.kind === 'leave' && (
          <ConfirmDialog
            title={`Save changes to "${name}"?`}
            message="The Document has changes that are not saved yet. Discard throws them away, and they cannot be recovered afterwards."
            confirm={{ label: 'Save' }}
            alternative={{ label: 'Discard', danger: true, onClick: () => void leave(true, modal.next) }}
            cancelLabel="Stay"
            onConfirm={() => {
              setModal(null)
              void save().then((ok) => {
                if (ok) void leave(false, modal.next)
              })
            }}
            onCancel={closeModal}
          />
        )}
        {modal?.kind === 'discard' && (
          <DiscardSketch
            onDiscard={() => {
              setModal(null)
              sketchStore.cancel()
            }}
            onKeep={closeModal}
          />
        )}
        {sharing && <ShareDialog document={{ id: documentId, name }} onClose={() => setSharing(false)} />}
        {modal?.kind === 'takeover' && (
          <ConfirmDialog
            title={`Take over "${name}"?`}
            message={`${holderPlace(holder)[0]!.toUpperCase()}${holderPlace(holder).slice(1)} will lose the right to edit it, and what it has not saved is not kept here.`}
            confirm={{ label: 'Take over', danger: true }}
            onConfirm={() => void doTakeOver()}
            onCancel={closeModal}
          />
        )}
        {modal?.kind === 'confirm' && (
          <ConfirmDialog
            title={modal.title}
            message={modal.text}
            confirm={{ label: modal.label, danger: true }}
            onConfirm={() => {
              setModal(null)
              modal.run()
            }}
            onCancel={closeModal}
          />
        )}
        {modal?.kind === 'message' && (
          <ConfirmDialog title={modal.title} message={modal.text} confirm={{ label: 'OK' }} cancelLabel={null} onConfirm={closeModal} onCancel={closeModal} />
        )}
      </div>
      </DialogHost>
    </ShellContext.Provider>
  )
}
