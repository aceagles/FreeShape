import { useEffect, useRef, useState } from 'react'
import type { ReactNode } from 'react'
import { UploadProgress } from '../files/UploadProgress'
import type { UploadState } from '../files/UploadProgress'
import { ConfirmDialog } from '../shell/Modal'
import { importFailure, importSketchFile, SKETCH_IMPORT_ACCEPT } from './importFile'

/**
 * Insert DXF/SVG (card I3.10): `pick` opens the device's file picker; the chosen file goes up with the progress bar and Cancel, and the
 * server adds its curves to the open sketch as one step (the sketch store takes the `sketch.changed` it pushes). A refusal is a message
 * with the server's reason. `element` is the progress and the message: render it once.
 *
 * As the Canvas picker (files/CanvasFlow.tsx), the file input is made when `pick` is called and is never put on the page.
 */
export function useSketchImport(target: { document: string; tab: string; client: string } | null): { pick: () => void; busy: boolean; element: ReactNode } {
  const [upload, setUpload] = useState<UploadState | null>(null)
  const [message, setMessage] = useState<{ title: string; text: string } | null>(null)
  const ctl = useRef<AbortController | null>(null)
  useEffect(() => () => ctl.current?.abort(), [])

  const send = async (file: File, to: NonNullable<typeof target>) => {
    const c = new AbortController()
    ctl.current = c
    setUpload({ name: file.name, sent: 0, total: file.size })
    try {
      await importSketchFile(to.document, to.tab, file, to.client, { signal: c.signal, onProgress: (sent, total) => setUpload({ name: file.name, sent, total }) })
    } catch (e) {
      if (!(e instanceof DOMException && e.name === 'AbortError')) setMessage({ title: `Could not insert "${file.name}"`, text: importFailure(e, file.name) })
    } finally {
      setUpload(null)
      ctl.current = null
    }
  }

  const pick = () => {
    if (target === null || ctl.current !== null) return
    const input = document.createElement('input')
    input.type = 'file'
    input.accept = SKETCH_IMPORT_ACCEPT
    input.addEventListener('change', () => {
      const file = input.files?.[0]
      if (file !== undefined) void send(file, target)
    })
    input.click()
  }

  const element = (
    <>
      {upload !== null && (
        <div className="export-saved up-note" data-testid="sketch-import-upload">
          <UploadProgress upload={upload} onCancel={() => ctl.current?.abort()} />
        </div>
      )}
      {message !== null && <ConfirmDialog title={message.title} message={message.text} confirm={{ label: 'OK' }} cancelLabel={null} onConfirm={() => setMessage(null)} onCancel={() => setMessage(null)} />}
    </>
  )
  return { pick, busy: upload !== null, element }
}
