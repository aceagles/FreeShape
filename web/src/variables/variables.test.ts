// @vitest-environment node
import { describe, expect, it } from 'vitest'
import { decodeOutputs, isVariables } from '../wire'
import type { VariablesOutputs } from '../wire'

/** A payload whose root is `root`, with no buffers (the same framing as the writer's). */
function headerOnly(root: unknown): Uint8Array {
  const text = new TextEncoder().encode(JSON.stringify({ version: 1, buffers_size: 0, root }))
  const out = new Uint8Array(Math.ceil((8 + text.length) / 8) * 8)
  out.set([0x46, 0x53, 0x57, 0x31])
  new DataView(out.buffer).setUint32(4, out.length - 8, true)
  out.set(text, 8)
  out.fill(0x20, 8 + text.length)
  return out
}

const dc = (f: Record<string, unknown>) => ({ $: 'dc', t: 'VariablesOutputs', f: { tab: 'T3', kind: 'variables', name: 'Variable Studio 1', revision: 4, consumes: { $: 'tuple', v: [] }, ...f } })

function decode(f: Record<string, unknown>): VariablesOutputs {
  const out = decodeOutputs(headerOnly(dc(f)))
  if (!isVariables(out)) throw new Error('not a Variable Studio')
  return out
}

describe('VariablesOutputs', () => {
  it('decodes rows, variables and errors', () => {
    const out = decode({
      rows: [
        { name: 'w', expression: '10' },
        { name: 'h', expression: 'w * 2' },
        { name: 'bad', expression: 'nope + 1' },
      ],
      variables: { w: 10, h: 20 },
      errors: { '2': 'nope is not defined' },
    })
    expect(out.kind).toBe('variables')
    expect(out.rows).toEqual([
      { name: 'w', expression: '10' },
      { name: 'h', expression: 'w * 2' },
      { name: 'bad', expression: 'nope + 1' },
    ])
    expect(out.variables).toEqual({ w: 10, h: 20 })
    expect(out.errors).toEqual({ '2': 'nope is not defined' })
  })

  it('decodes an empty Variable Studio', () => {
    const out = decode({ rows: [], variables: {}, errors: {} })
    expect([out.rows, out.variables, out.errors]).toEqual([[], {}, {}])
  })

  it('decodes an older payload without errors as an empty map', () => {
    const out = decode({ rows: [{ name: 'w', expression: '1' }], variables: { w: 1 } })
    expect(out.errors).toEqual({})
    expect(out.variables).toEqual({ w: 1 })
  })
})
