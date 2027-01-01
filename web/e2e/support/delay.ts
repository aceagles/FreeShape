import type { Page } from '@playwright/test'

/**
 * A test transport delay (I5.1): every WebSocket the page opens from now on holds each message for half of `roundTrip` ms
 * on its way out and half on its way in, in order, as a far server would. HTTP is not delayed. Call it before the page is
 * opened.
 */
export const delaySocket = (page: Page, roundTrip: number): Promise<unknown> =>
  page.addInitScript((half) => {
    const Real = window.WebSocket
    window.WebSocket = class extends Real {
      constructor(url: string | URL, protocols?: string | string[]) {
        super(url, protocols)
        const late = new WeakSet<Event>()
        // the first listener there is: it keeps the message from the page's own until its time has come
        this.addEventListener('message', (ev) => {
          if (late.has(ev)) return
          ev.stopImmediatePropagation()
          setTimeout(() => {
            const again = new MessageEvent('message', { data: ev.data as unknown, origin: ev.origin })
            late.add(again)
            this.dispatchEvent(again)
          }, half)
        })
      }
      override send(data: Parameters<WebSocket['send']>[0]): void {
        setTimeout(() => {
          if (this.readyState === Real.OPEN) super.send(data)
        }, half)
      }
    }
  }, roundTrip / 2)
