import { act, cleanup, render, screen } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { GizmoPad } from './GizmoOverlay'
import { MAX_TYPED_TURN } from './gizmo'

// FS-78: a typed turn is taken by the server in steps, so its cost grows with the angle and one move is capped at ten
// turns. The pad says so in plain words and sends nothing; the server refuses the same (tests/test_assembly_typed_amount.py).
afterEach(() => cleanup())

function open(kind: 'turn' | 'move', value: number) {
  const onApply = vi.fn()
  const onClose = vi.fn()
  render(<GizmoPad kind={kind} value={value} onApply={onApply} onClose={onClose} />)
  const tap = (...names: string[]) => names.forEach((n) => act(() => screen.getByRole('button', { name: n }).click()))
  return { onApply, onClose, tap }
}

it('an angle more than ten turns from the one shown is refused with a message, and nothing is applied', () => {
  expect(MAX_TYPED_TURN).toBe(3600)
  const { onApply, onClose, tap } = open('turn', 10)
  tap('1', '0', '0', '0', '0', '0', '0', '0', '0', 'Enter') // a slip on the pad: 100000000
  expect(screen.getByRole('alert').textContent).toBe('Type an angle within 10 turns (3600 deg) of the 10 deg it is at.')
  expect(onApply).not.toHaveBeenCalled()
  expect(onClose).not.toHaveBeenCalled()
})

it('ten turns on from the angle shown is the most that is applied', () => {
  const far = open('turn', 10)
  far.tap('3', '6', '1', '1', 'Enter')
  expect(far.onApply).not.toHaveBeenCalled()
  cleanup()
  const most = open('turn', 10)
  most.tap('3', '6', '1', '0', 'Enter')
  expect(most.onApply).toHaveBeenCalledWith(3610)
  expect(most.onClose).toHaveBeenCalledTimes(1)
})

it('a distance has no such limit: a slide is one solve however far', () => {
  const { onApply, tap } = open('move', 5)
  tap('9', '0', '0', '0', '0', 'Enter')
  expect(onApply).toHaveBeenCalledWith(90000)
})
