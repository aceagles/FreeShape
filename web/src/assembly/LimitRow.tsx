import { formatNumber } from '../pad/editor'
import type { FieldSpec } from '../dialog/dialogApi'
import { DesktopNumberRow, NumberRow } from '../dialog/fields'
import type { RowKeys } from '../dialog/fields'
import type { LimitKey, MateLimit } from './mates'

export const NO_LIMIT = 'No limit'

/**
 * One end of a freedom's limit, a number row in the freedom's unit that is empty for no bound (card I2.2). The pad and the typed
 * field send only numbers, so a bound is taken off with the clear button beside the field. A held limit is marked on its row.
 */
export function LimitRow({
  limit,
  end,
  field,
  sent,
  held,
  desktop,
  editing,
  error,
  keys,
  onEdit,
  onDone,
  onCommit,
  onClear,
}: {
  limit: MateLimit
  end: 'min' | 'max'
  field: LimitKey
  /** What was sent for this end and has no answer yet. */
  sent: unknown
  /** The preview ended with this bound held. */
  held: boolean
  desktop: boolean
  editing: boolean
  error: string | null
  keys: RowKeys
  onEdit: () => void
  onDone: () => void
  onCommit: (text: string) => void
  onClear: () => void
}) {
  const bound = limit[end]
  const label = `${limit.label} ${end}`
  const spec: FieldSpec = { key: field, kind: 'num', standard: true, visible: true, label, unit: limit.unit }
  const value = bound === null ? undefined : { value: bound, text: formatNumber(bound) }
  const clear =
    bound === null ? null : (
      <button type="button" className="mate-limit-clear" aria-label={`${NO_LIMIT}: ${label}`} title={NO_LIMIT} onClick={onClear}>
        ×
      </button>
    )
  return (
    <div className="mate-limit" data-limit={field} data-held={held ? '' : undefined}>
      {desktop && !editing ? (
        <div className="mate-limit-line">
          <DesktopNumberRow spec={spec} value={value} sent={sent} error={error} variables={[]} keys={keys} onCommit={onCommit} onPad={onEdit} />
          {clear}
        </div>
      ) : (
        <NumberRow spec={spec} value={value} sent={sent} error={error} info={null} editing={editing} variables={[]} flip={clear} onEdit={onEdit} onCommit={onCommit} onDone={onDone} />
      )}
      {held && (
        <span className="mate-limit-held" data-testid="mate-limit-held">
          Held here
        </span>
      )}
    </div>
  )
}
