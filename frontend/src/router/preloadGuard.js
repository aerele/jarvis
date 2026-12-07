// The router's reaction to Vite's `vite:preloadError`, kept apart from the router so it
// can be tested without loading every view.
import { isHolidayLoading } from "@/lib/holidayWorn";
import { isSceneLoading } from "@/lib/holidayScenes";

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

/**
 * The listener for `vite:preloadError`. A stale route chunk is recovered by one
 * reload; a holiday chunk is left alone.
 *   isChunkLoadError(payload)  true when the failure is a missing/stale chunk
 *   recover()                  reloads to the route being navigated to; false when it
 *                              declined (it reloaded a moment ago)
 *
 * Only a failure that is being reloaded away is swallowed. Vite then resolves the import
 * to undefined, so a swallowed failure with no reload coming would leave the route
 * resolving to nothing ("Couldn't resolve component") instead of the real error.
 */
export function createPreloadErrorHandler({ isChunkLoadError, recover }) {
	return (event) => {
		const payload = event && event.payload;
		if (isHolidayPreloadError(payload)) return;
		if (isChunkLoadError(payload) && recover() !== false) event.preventDefault();
	};
}
