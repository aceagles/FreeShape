import { useState } from 'react'
import { downloadFile } from '../files/filesApi'
import { tabPath } from '../net/api'
import { Icon, paths } from '../shell/icons'
import { Popover, PopoverItem, anchorOf } from '../shell/Popover'
import type { Anchor } from '../shell/Popover'
import './drawingMenu.css'

/** The files a Drawing tab exports (cards I4.10, I4.11): the routes `.../drawing.svg`, `.dxf` and `.pdf`. */
export const DRAWING_EXPORTS = [
  { ext: 'svg', label: 'Export SVG' },
  { ext: 'dxf', label: 'Export DXF' },
  { ext: 'pdf', label: 'Export PDF' },
] as const
export type DrawingExport = (typeof DRAWING_EXPORTS)[number]['ext']

/** The URL path of a Drawing tab's export of this type. The server sends it as a download and writes nothing. */
export function drawingExportPath(doc: string, tab: string, ext: DrawingExport): string {
  return `${tabPath(doc, tab)}/drawing.${ext}`
}

/**
 * The Drawing tab's menu, floated at the top right of the view so it shows whatever the tab body draws: one button that
 * opens Export SVG, Export DXF and Export PDF. Each is a download; a refusal goes to `onError` as the person's message.
 */
export function DrawingMenu({ documentId, tab, tabName, onError }: { documentId: string; tab: string; tabName: string; onError: (title: string, text: string) => void }) {
  const [anchor, setAnchor] = useState<Anchor | null>(null)
  const close = () => setAnchor(null)
  const run = (ext: DrawingExport) => {
    close()
    downloadFile(drawingExportPath(documentId, tab, ext), `${tabName || 'drawing'}.${ext}`).catch((e: unknown) =>
      onError(`Could not export ${ext.toUpperCase()}`, e instanceof Error ? e.message : String(e)),
    )
  }
  return (
    <>
      <button type="button" className="drawing-menu-button" data-testid="drawing-menu" aria-haspopup="menu" onClick={(e) => setAnchor(anchor === null ? anchorOf(e.currentTarget) : null)}>
        <Icon d={paths.export} px={18} />
        <span>Drawing</span>
      </button>
      {anchor !== null && (
        <Popover anchor={anchor} label="Drawing" onClose={close}>
          {DRAWING_EXPORTS.map(({ ext, label }) => (
            <PopoverItem key={ext} label={label} icon={<Icon d={paths.download} />} onClick={() => run(ext)} />
          ))}
        </Popover>
      )}
    </>
  )
}
