# 18. Pen hover is a preview

Date: 2027-01-01

## Status

Accepted. Amends [ADR 0013](0013-ipad-editing-uses-a-browser-client-not-the-streamed-desktop.md): its context ("It reports no pen hover") and its consequence that "nothing relies on hover" are now limited to a pen that cannot hover.

## Context

ADR 0013 built the browser client to the input limits the iPad input spike measured. The spike (2026-11-15, `docs/spike/ipad-input-findings.md` on `spike/ipad-input`) used a first-generation Apple Pencil in Chrome on iPadOS 18.6.2 and saw no pen hover: a pen above the glass sent no moves. Safari was not tested. So the pen Aims while down and Commits on release, and nothing depends on hover.

The Apple Pencil Pro (and the second-generation Pencil on an M2 or later iPad Pro) is sensed above the glass. WebKit reports that as pen pointer events with no buttons down while the pen is in range (iPadOS 16.1 and later). The Pointer Events spec says the same: a pen in the air sends `pointermove` with `buttons` 0, and `pointerleave` when it goes out of range.

The iPad probe for this work (card I1.1 of the Pencil Pro hover plan) has not been run. Nobody has measured what Chrome or Safari on iPadOS sends for a Pencil Pro hover. The build follows the Pointer Events spec and WebKit's account of Pencil hover. Every rule it assumes is in `web/src/input/penHover.ts`, marked unverified, so a probe result changes that one file. The probe must confirm those rules before Adam's hand check on the iPad.

Alternatives considered:

- **Leave hover out.** Keeps ADR 0013 as it is, but a Pencil Pro user sees nothing until the pen touches, when the same pen could show what a tap would pick.
- **Let hover act** (select on hover, or start a drag from it). It would split the pen into two ways of working, one for pens that hover and one for pens that do not, and a pen that drifts in range would change the model.

## Decision

Pen hover only adds a preview. It never selects, places, drags or commits anything.

- **What it shows.** In Part Studio and Assembly, the item under a hovering pen is highlighted in the pre-selection (Aim) look, with the pen's pick radius and the selection filter. In a sketch, Select and the picking tools highlight the item under the pen and show their preview; a drawing tool shows its ghost (the cursor mark, the snap marker and the band from the points placed).
- **What does not change.** Press to Aim, lift to Commit, the pen's selection box and finger navigation work as before. A pen without hover, or a browser that sends none, works exactly as it did.
- **At most one pick per frame.** Hover samples are kept and the latest is sent on the next animation frame, so a pen that reports at 240 Hz costs one hit test per frame.
- **When it clears.** A hover ends on `pointerleave` or `pointercancel` from the pen, when the pen touches down, when a finger lands, when 250 ms pass with no hover move, or when the pen's handler changes (a tool or mode switch). No hover is sent while the pen is down, while a Drag handle or the hold menu has a pointer, or while a finger is down.

Out of scope: squeeze, double-tap, barrel roll and haptics (they need a native wrapper), a marker at the pen's tip, tooltips on hover, hover on manipulator handles and in Drawings, and pen and finger together.

## Consequences

- ADR 0013's design rule narrows: hover now previews, but nothing relies on it. Every feature must still work with a pen that cannot hover.
- The rules in `web/src/input/penHover.ts` are assumptions until the I1.1 probe runs: hover is a pen `pointermove` with `buttons` 0, it ends on `pointerleave` or `pointercancel`, it idles out after 250 ms, any pen pointer id counts, and no hover while a finger is down. If the probe finds that a still pen sends no moves, the 250 ms idle would end a hover the user is still holding, and that value must grow.
- The browser spec `web/e2e/s4_pen_hover.spec.ts` checks the preview with synthetic pen events, as the other pen specs do (WebKit under Playwright has no pen device). It proves the client's side, not what an iPad sends.
- Adding hover to a new tool means giving its pen handler `hover` and `hoverEnd`. A handler without them sees no change.
