/**
 * The pad that is open takes a variable name from outside it (the defined-variables panel's tap). Each live pad session
 * registers here while it listens; the newest one is the one a tap reaches.
 */
type Take = (name: string) => void

const sinks: Take[] = []

/** Register a pad session's taker; returns the function that removes it. */
export function registerPadSink(take: Take): () => void {
  sinks.push(take)
  return () => {
    const i = sinks.lastIndexOf(take)
    if (i >= 0) sinks.splice(i, 1)
  }
}

/** Type `#name` into the newest open pad; false when no pad is open. */
export function typeVariableIntoPad(name: string): boolean {
  const take = sinks[sinks.length - 1]
  if (take === undefined) return false
  take(name)
  return true
}
