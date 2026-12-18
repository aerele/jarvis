// Chat scroll rules ("stick to bottom", the way Claude.ai scrolls), kept here so they are
// unit-testable apart from the (huge) ChatView SFC.
//
//   * Send: land on the bottom. The question sits just above the composer; the view
//     never jumps the question to the top.
//   * While the reply streams: keep following its newest lines, as long as the reader
//     is pinned to the bottom. A long answer shows its last lines; a short one does
//     not move at all.
//   * The reader's own upward move (wheel, touch drag, keys, scrollbar) unpins at once,
//     however small. Nothing the app does (text growing, a reload, its own scrollTo)
//     ever unpins or re-pins.
//   * Scrolling back down to near the bottom, or the jump-to-latest arrow, re-pins.

// How close to the bottom a reader's own scroll must land to re-pin.
export const PIN_PX = 70;

// Follow the newest text whenever the reader is pinned. Streaming does not block it:
// the reader escapes by scrolling up, which unpins (see readerScroll).
export function shouldFollowBottom({ pinned }) {
	return !!pinned;
}

// One scroll event: what it means for the pin.
// `prev` is the last {top, height} seen; `now` the current {top, height, distance}.
// Returns true (pin), false (unpin) or null (leave the pin as it is).
// - scrollTop went DOWN while the content did not shrink: the reader moved up, unpin.
//   A shrink clamps scrollTop too, but that is the app, not the reader.
// - At or near the bottom: pin.
export function readerScroll(prev, now) {
	const movedUp = now.top < prev.top - 1 && now.height >= prev.height;
	if (movedUp && now.distance > 1) return false;
	if (now.distance <= PIN_PX) return true;
	return null;
}

// Wheel or touch input that scrolls the thread up: unpin before the scroll event, so a
// chunk arriving in the same frame cannot pull the reader back down.
export function isUpwardWheel(event) {
	return !!event && event.deltaY < 0;
}
export function isUpwardTouch(startY, nowY) {
	// The finger moves DOWN the screen to scroll the content up.
	return startY != null && nowY - startY > 4;
}

// The jump-to-latest arrow is only useful when the thread really overflows its
// viewport AND the reader is more than `threshold` px above the newest message.
// Geometry only: a short chat that fits never shows it, whatever the scroll
// bookkeeping says.
export function needsJumpArrow({ scrollHeight, clientHeight, scrollTop }, threshold = 140) {
	if (scrollHeight <= clientHeight) return false;
	return scrollHeight - scrollTop - clientHeight > threshold;
}
