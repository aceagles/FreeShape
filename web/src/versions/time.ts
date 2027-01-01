const format = new Intl.DateTimeFormat('en-GB', { day: 'numeric', month: 'short', year: 'numeric', hour: '2-digit', minute: '2-digit' })

/** "24 Dec 2026, 14:02"; empty for a time the server did not give. */
export const formatTime = (ms: number): string => (Number.isFinite(ms) ? format.format(ms) : '')
