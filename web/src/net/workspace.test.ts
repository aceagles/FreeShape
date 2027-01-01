import { afterEach, expect, it } from 'vitest'
import { documentMessage, documentUrl, MAIN, setPast, setWorkspace } from './workspace'

afterEach(() => setWorkspace('d', MAIN))

it('leaves every URL and message alone on main', () => {
  expect(documentUrl('/documents/d/tabs/T1/display')).toBe('/documents/d/tabs/T1/display')
  const m = { type: 'subscribe', document: 'd' }
  expect(documentMessage(m)).toBe(m)
})

it('adds the Workspace to that Document only, after any query it has', () => {
  setWorkspace('d', 'alt')
  expect(documentUrl('/documents/d/open')).toBe('/documents/d/open?workspace=alt')
  expect(documentUrl('/documents/d/archive?save=1')).toBe('/documents/d/archive?save=1&workspace=alt')
  expect(documentUrl('/documents/d/history?workspace=main')).toBe('/documents/d/history?workspace=main')
  expect(documentUrl('/documents/other/tabs')).toBe('/documents/other/tabs')
  expect(documentUrl('/documents')).toBe('/documents')
  setPast('d', { at: 'm1', title: '', detail: '' })
  expect(documentUrl('/documents/d/meshes/k')).toBe('/documents/d/meshes/k?workspace=%40m1')
  expect(documentMessage({ type: 'subscribe', document: 'd' })).toEqual({ type: 'subscribe', document: 'd', workspace: '@m1' })
})
