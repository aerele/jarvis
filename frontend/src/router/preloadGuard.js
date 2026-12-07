// The router's reaction to Vite's `vite:preloadError`, kept apart from the router so it
// can be tested without loading every view.
import { isHolidayLoading } from "@/lib/holidayWorn";
import { isSceneLoading } from "@/lib/holidayScenes";
import {
	markStaleChunkOffline,
	markStaleChunkReload,
	reportStaleChunkUnrecovered,
} from "@/lib/errorReporter";

// A file name in the message that belongs to the holiday art chunk (`holiday-*.js`).
export function isHolidayChunk(err) {
	return /\/holiday-[^/\s]*\.js/.test(String((err && (err.message || err)) || ""));
}

// The holiday art (worn item, welcome scene) is optional decoration with its own loaders,
// which catch a failure and leave the mark plain or the scene out. A failed holiday
// chunk must never reload the page (a reload loses an unsent draft). Chrome and Firefox
// name the file in the message; Safari says only "Importing a module script failed.", so
// the loader's own in-flight flag is the second test.
export function isHolidayPreloadError(payload) {
	return isHolidayLoading() || isSceneLoading() || isHolidayChunk(payload);
}

// A chunk a stale tab can no longer load: the build it was opened on is gone after a
// deploy. A route's stylesheet fails with Vite's own "Unable to preload CSS for <file>".
export function isChunkLoadError(err) {
	const msg = String((err && (err.message || err)) || "");
	return (
		/dynamically imported module/i.test(msg) ||
		/Importing a module script failed/i.test(msg) ||
		/error loading dynamically imported module/i.test(msg) ||
		/ChunkLoadError/i.test(msg) ||
		/Loading (CSS )?chunk .* failed/i.test(msg) ||
		/Unable to preload CSS for /i.test(msg)
	);
}

// ── Recover from a stale SPA tab after a deploy ──────────────────────────────
// Routes are lazy-loaded and every build content-hashes its chunks. After a redeploy, a
// tab that loaded the OLD index still asks for the OLD file names, which no longer exist,
// so opening a route not yet loaded fails ("Failed to fetch dynamically imported module",
// "Unable to preload CSS for ...") and the user is stranded. The fix is ONE full-page load
// of the intended path, so the browser pulls the fresh index and chunks.
//
// The loop bound is the build, not the clock. Before reloading, the guard stamps the
// entry script the tab ran (the hashed index-*.js) in sessionStorage; the page that the
// reload brings up records, at boot, the entry it actually loaded (noteRecoveryLanding).
// If that page then fails the same way within SAME_BUILD_WINDOW_MS, the reload did not
// help: the file is really missing from the build being served (a half-finished build),
// and reloading again would loop. The window lets a tab that reloaded on a transient
// failure recover again later, once a real deploy makes it stale. The 15 s window stays
// as a second bound, the only one when the entry cannot be read.
export const RELOAD_STAMP = "jarvis:stale-chunk-reload-at";
export const RELOAD_WINDOW_MS = 15000;
export const SAME_BUILD_WINDOW_MS = 5 * 60 * 1000;

let _reloading = false;

// The hashed entry script this page was loaded with (the only module script in jarvis.html).
export function currentEntry(doc = globalThis.document) {
	try {
		const script = doc.querySelector('script[type="module"][src]');
		return (script && script.src) || "";
	} catch {
		return "";
	}
}

function _env(env) {
	let storage = env.storage;
	try {
		storage = storage || globalThis.sessionStorage; // the getter throws in a sandboxed frame
	} catch {
		storage = null;
	}
	return {
		storage,
		location: env.location || globalThis.location,
		nav: "navigator" in env ? env.navigator : globalThis.navigator,
		entry: "entry" in env ? env.entry : currentEntry(),
		now: env.now ? env.now() : Date.now(),
	};
}

// {at, from} while a reload is on its way, {at, from, entry, landed} once its page booted;
// a bare number is the stamp an older build wrote (time only).
function readStamp(storage) {
	const raw = storage.getItem(RELOAD_STAMP);
	if (!raw) return null;
	let value;
	try {
		value = JSON.parse(raw);
	} catch {
		return null;
	}
	if (typeof value === "number") return { at: value };
	if (!value || typeof value !== "object") return null;
	return value;
}

/**
 * At boot: if this page is the result of a recovery reload, record the entry it loaded,
 * so a failure on it is compared with the build the reload actually brought.
 */
export function noteRecoveryLanding(env = {}) {
	const { storage, entry, now } = _env(env);
	try {
		const stamp = readStamp(storage);
		if (!stamp || !stamp.from || stamp.landed) return;
		storage.setItem(RELOAD_STAMP, JSON.stringify({ ...stamp, entry, landed: now }));
	} catch {
		// No storage: recoverFromStaleChunk declines on its own.
	}
}

// Why a reload would not help, or "" when it would.
function declineReason({ storage, nav, entry, now }) {
	// A reload while offline only swaps the failed navigation for the browser's offline page.
	if (nav && nav.onLine === false) return "offline";
	let stamp;
	try {
		stamp = readStamp(storage);
	} catch {
		return "no_storage";
	}
	if (!stamp) return "";
	// The build the last reload brought (or left, if its landing was not recorded).
	const reloadedTo = stamp.landed ? stamp.entry : stamp.from;
	const since = Number(stamp.landed || stamp.at) || 0;
	if (entry && reloadedTo === entry && now - since < SAME_BUILD_WINDOW_MS) return "same_build";
	if (stamp.at && now - stamp.at < RELOAD_WINDOW_MS) return "recent_reload";
	return "";
}

/**
 * Reload a stale tab onto the new build, at most once per build.
 *   targetFullPath  the route being opened (base-relative, e.g. "/macros"); defaults to
 *                   the current URL
 *   error           the failure, reported as stale_chunk_unrecovered when no reload comes
 *   env             storage / location / navigator / entry / now, for tests
 * Returns true when a reload is under way (the failure can be swallowed), false when it
 * declined (the failure must surface).
 */
export function recoverFromStaleChunk(targetFullPath, error, env = {}) {
	// A second failure while the first one's reload is under way: nothing more to do.
	if (_reloading) return true;
	const { storage, location, nav, entry, now } = _env(env);

	let reason = declineReason({ storage, nav, entry, now });
	if (!reason) {
		try {
			storage.setItem(RELOAD_STAMP, JSON.stringify({ at: now, from: entry }));
		} catch {
			// No stamp means no bound: a missing file would reload forever.
			reason = "no_storage";
		}
	}
	if (reason === "offline") {
		// Not a stale build; the failures of this outage are network noise.
		markStaleChunkOffline();
		return false;
	}
	if (reason) {
		const msg = String((error && (error.message || error)) || "");
		reportStaleChunkUnrecovered({
			error_class: (error && error.name) || "ChunkLoadError",
			message: `Stale chunk not reloaded (${reason}): ${msg}`,
			stack: error && error.stack,
		});
		return false;
	}

	_reloading = true;
	markStaleChunkReload();
	const path = targetFullPath || location.pathname + location.search + location.hash;
	// The router base is "/jarvis"; a route's fullPath is base-relative.
	const url = path.startsWith("/jarvis")
		? path
		: "/jarvis" + (path.startsWith("/") ? path : "/" + path);
	// assign() to a URL that differs only by its hash does not load the page.
	if (url.split("#")[0] === location.pathname + location.search) location.reload();
	else location.assign(url);
	return true;
}

/** Test-only: forget a reload under way. */
export function _resetReloadForTests() {
	_reloading = false;
}

/**
 * The listener for `vite:preloadError`. A stale route chunk is recovered by one
 * reload; a holiday chunk is left alone.
 *   isChunkLoadError(payload)  true when the failure is a missing/stale chunk
 *   recover(payload)           reloads to the route being navigated to; false when it
 *                              declined (see recoverFromStaleChunk)
 *
 * Only a failure that is being reloaded away is swallowed. Vite then resolves the import
 * to undefined, so a swallowed failure with no reload coming would leave the route
 * resolving to nothing ("Couldn't resolve component") instead of the real error.
 */
export function createPreloadErrorHandler({ isChunkLoadError, recover }) {
	return (event) => {
		const payload = event && event.payload;
		if (isHolidayPreloadError(payload)) return;
		if (isChunkLoadError(payload) && recover(payload) !== false) event.preventDefault();
	};
}
