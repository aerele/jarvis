import { prefs } from "./prefs.js";

// Short buzzes that confirm a tap landed, like a native app. Android only: iOS Safari
// has no vibration API, so there this is a no-op. Off in Settings, it is silent too.
const PATTERNS = {
	tap: 8, // a send, a pick
	success: [10, 60, 18], // an approval went through
	warn: [24, 40, 24], // something failed
};

export function canVibrate() {
	return typeof navigator !== "undefined" && typeof navigator.vibrate === "function";
}

export function haptic(kind = "tap") {
	if (!prefs.haptics || !canVibrate()) return;
	try {
		navigator.vibrate(PATTERNS[kind] ?? PATTERNS.tap);
	} catch {
		/* a browser may refuse without a user gesture; never fatal */
	}
}
