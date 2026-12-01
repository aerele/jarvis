// The boot splash is plain HTML + CSS in index.html (#jv-splash): it paints before any JS runs.
// The app takes it away once it has mounted and the first route is ready, with a short fade
// (none with reduced motion).

const FADE_MS = 120;

// True until the first chat view of this page load has asked: that one starts its skeleton at
// once (the splash has just left, a blank column would follow it). Later mounts wait first.
let firstLoad = true;
export function takeFirstLoad() {
	const was = firstLoad;
	firstLoad = false;
	return was;
}
export function resetFirstLoad() {
	firstLoad = true;
}

export function hideBootSplash(doc = document, win = window) {
	const el = doc.getElementById("jv-splash");
	if (!el) return;
	const reduced = !!win.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
	const done = () => el.remove();
	if (reduced) return done();
	el.classList.add("jv-splash-out");
	// transitionend can be missed (a hidden tab): the timer removes it either way
	setTimeout(done, FADE_MS + 80);
}

// After the first route resolves and one frame has painted, so no blank frame shows between.
export function hideBootSplashWhenReady(router, doc = document, win = window) {
	const go = () => win.requestAnimationFrame(() => hideBootSplash(doc, win));
	Promise.resolve(router.isReady()).then(go, go);
}
