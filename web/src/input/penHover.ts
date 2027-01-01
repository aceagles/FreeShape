/**
 * Pen hover (card I1.2): what the pointer module takes for an Apple Pencil held above the screen. Nobody has yet measured
 * what Chrome or Safari on iPadOS send for a Pencil Pro hover (that is the I1.1 probe), so every rule here is built from the
 * Pointer Events spec and WebKit's account of Pencil hover (iPadOS 16.1 and later: pen pointer events with no buttons while
 * the pen is in range). Each one is unverified until the probe has run; a probe result should change this file and no other.
 *
 * Tilt (`altitudeAngle`, `azimuthAngle`) is not carried on a hover point: nothing uses it yet, and whether Safari sends it
 * in the air is for the probe to say. A hover point has the fields a pen point always has.
 */

/**
 * A hover ends this long (ms) after the last hover move. A fallback: the spec sends `pointerleave` when the pen goes out of
 * range, but if a browser sends nothing when the pen lifts away, the hover would otherwise stay on screen. Unverified until
 * the I1.1 probe, which should also say how often a still pen in range sends moves (if it sends none, this ends a hover the
 * user is still holding, and the value must grow).
 */
export const HOVER_IDLE_MS = 250

/**
 * A hover sample is a pen `pointermove` with no buttons down. By the spec a pen in contact has the tip button (1) down, so
 * buttons 0 means the pen is in the air. Pressure is not also required to be 0: the spec says it is 0 with no buttons, so
 * checking it adds nothing, and a browser that reports a stray pressure in the air would lose every hover to it. A barrel
 * button held in the air (buttons 2) is not a hover either: nothing uses it yet. Unverified until the I1.1 probe.
 */
export const isPenHoverMove = (e: PointerEvent): boolean => e.type === 'pointermove' && e.pointerType === 'pen' && e.buttons === 0

/**
 * The events that end a hover: `pointerleave` (the pen went out of range, or off the view) and `pointercancel` (the
 * browser took the pen away). `pointerout` is left out: on the canvas, which has no children, it comes with every
 * `pointerleave` and would only repeat it; on an element with children it also fires when the pen crosses into a child,
 * which is no end of hover. Unverified until the I1.1 probe.
 */
export const HOVER_END_EVENTS: ReadonlySet<string> = new Set(['pointerleave', 'pointercancel'])

/** Whether `e` ends a hover (a pen event of a type in HOVER_END_EVENTS). */
export const isPenHoverEnd = (e: PointerEvent): boolean => e.pointerType === 'pen' && HOVER_END_EVENTS.has(e.type)

/**
 * A hover from any pen pointerId is taken, not only the id of the last press: a browser may give the pen a new id each time
 * it comes into range or lifts, and there is one Pencil. Hover samples from two ids in turn are one hover. Set false, a
 * sample from a pen id other than the one hovering now is dropped until that hover ends. Unverified until the I1.1 probe.
 */
export const HOVER_ANY_PEN_ID: boolean = true

/**
 * No hover while a finger is down: fingers navigate, and a hover highlight drawn under a view that is turning is stale at
 * once. A finger that lands ends a hover, palm included (iPadOS is expected to reject a resting palm while the Pencil is in
 * use, and send nothing for it). Unverified until the I1.1 probe.
 */
export const HOVER_WITH_FINGERS: boolean = false

