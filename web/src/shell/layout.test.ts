import { expect, it } from 'vitest'
import { drawerState, drawerWidth, PHONE_BELOW, phoneUpright } from './layout'

// FS-78: on a phone held upright the left column is a drawer over the view
it('a phone held upright is under 600 px wide and taller than wide', () => {
  expect(phoneUpright(402, 874)).toBe(true)
  expect(phoneUpright(390, 844)).toBe(true)
  expect(phoneUpright(PHONE_BELOW - 1, 900)).toBe(true)
  // on its side, a tablet upright, a tablet, a desktop
  expect(phoneUpright(874, 402)).toBe(false)
  expect(phoneUpright(844, 390)).toBe(false)
  expect(phoneUpright(PHONE_BELOW, 900)).toBe(false)
  expect(phoneUpright(768, 1024)).toBe(false)
  expect(phoneUpright(1024, 768)).toBe(false)
  expect(phoneUpright(1440, 900)).toBe(false)
  // a narrow desktop window that is wider than tall is not a phone upright
  expect(phoneUpright(500, 400)).toBe(false)
  expect(phoneUpright(400, 400)).toBe(false)
})

it('the open drawer is the panel wide and leaves a rail of the view on a very narrow screen', () => {
  expect(drawerWidth(402)).toBe(280)
  expect(drawerWidth(390)).toBe(280)
  expect(drawerWidth(336)).toBe(280)
  expect(drawerWidth(320)).toBe(264)
  expect(drawerWidth(40)).toBe(0)
})

it('the column is a drawer only on a phone held upright with nothing open in it', () => {
  expect(drawerState(true, false, false)).toBe('closed')
  expect(drawerState(true, true, false)).toBe('open')
  // a dialog in the column: the column is in the row, whatever the drawer was
  expect(drawerState(true, false, true)).toBeNull()
  expect(drawerState(true, true, true)).toBeNull()
  // every other screen
  for (const open of [false, true]) for (const busy of [false, true]) expect(drawerState(false, open, busy)).toBeNull()
})
