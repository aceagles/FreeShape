import { act, cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { BuildCheck } from '../net/buildCheck'
import { UpdateBanner } from './UpdateBanner'

afterEach(cleanup)

const press = (type: 'pointerdown' | 'pointerup' | 'pointercancel', pointerId = 1) =>
  act(() => {
    const e = new Event(type, { bubbles: true })
    Object.defineProperty(e, 'pointerId', { value: pointerId })
    document.body.dispatchEvent(e)
  })

function setup(served = 'B') {
  const state = { served }
  const build = new BuildCheck('A', async () => state.served)
  const reload = vi.fn()
  render(
    <>
      <input data-testid="field" />
      <UpdateBanner build={build} reload={reload} />
    </>,
  )
  return { build, reload, state }
}

it('shows nothing while the server serves the build this page runs', async () => {
  const { build } = setup('A')
  await act(() => build.check())
  expect(screen.queryByTestId('update-banner')).toBeNull()
})

it('offers a reload when the server serves another build, and reloads only on Reload', async () => {
  const { build, reload } = setup()
  expect(screen.queryByTestId('update-banner')).toBeNull()
  await act(() => build.check())
  const banner = screen.getByTestId('update-banner')
  expect(banner.textContent).toContain('A new version is available')
  expect(banner.getAttribute('role')).toBe('status')
  expect(reload).not.toHaveBeenCalled()
  fireEvent.click(screen.getByRole('button', { name: 'Reload' }))
  expect(reload).toHaveBeenCalledTimes(1)
})

it('takes no focus when it appears', async () => {
  const { build } = setup()
  const field = screen.getByTestId('field')
  field.focus()
  await act(() => build.check())
  expect(screen.getByTestId('update-banner')).toBeTruthy()
  expect(document.activeElement).toBe(field)
})

it('Later hides it, and the next check brings it back', async () => {
  const { build } = setup()
  await act(() => build.check())
  fireEvent.click(screen.getByRole('button', { name: 'Later' }))
  expect(screen.queryByTestId('update-banner')).toBeNull()
  await act(() => build.check())
  expect(screen.getByTestId('update-banner')).toBeTruthy()
})

it('goes away when the server serves this build again', async () => {
  const { build, state } = setup()
  await act(() => build.check())
  expect(screen.getByTestId('update-banner')).toBeTruthy()
  state.served = 'A'
  await act(() => build.check())
  expect(screen.queryByTestId('update-banner')).toBeNull()
})

it('waits for the end of a press (a drag, a sketch stroke) before it appears', async () => {
  const { build } = setup()
  press('pointerdown', 1)
  press('pointerdown', 2)
  await act(() => build.check())
  expect(screen.queryByTestId('update-banner')).toBeNull()
  press('pointerup', 1)
  expect(screen.queryByTestId('update-banner')).toBeNull()
  press('pointercancel', 2)
  expect(screen.getByTestId('update-banner')).toBeTruthy()
})

it('stays on screen through a press once it is there', async () => {
  const { build } = setup()
  await act(() => build.check())
  press('pointerdown')
  expect(screen.getByTestId('update-banner')).toBeTruthy()
  press('pointerup')
  expect(screen.getByTestId('update-banner')).toBeTruthy()
})

it('a press the window never saw end does not hold it back once the window loses focus', async () => {
  const { build } = setup()
  press('pointerdown')
  await act(() => build.check())
  expect(screen.queryByTestId('update-banner')).toBeNull()
  act(() => {
    window.dispatchEvent(new Event('blur'))
  })
  expect(screen.getByTestId('update-banner')).toBeTruthy()
})
