import fs from "node:fs";
import path from "node:path";
import { describe, it, expect, vi, beforeEach } from "vitest";

const state = vi.hoisted(() => ({ loading: false, sceneLoading: false }));
vi.mock("@/lib/holidayWorn", () => ({ isHolidayLoading: () => state.loading }));
vi.mock("@/lib/holidayScenes", () => ({ isSceneLoading: () => state.sceneLoading }));
const reporter = vi.hoisted(() => ({
	markStaleChunkReload: vi.fn(),
	markStaleChunkOffline: vi.fn(),
	reportStaleChunkUnrecovered: vi.fn(),
}));
vi.mock("@/lib/errorReporter", () => reporter);

import {
	createPreloadErrorHandler,
	isChunkLoadError,
	isHolidayChunk,
	isHolidayPreloadError,
	recoverFromStaleChunk,
	noteRecoveryLanding,
	currentEntry,
	RELOAD_STAMP,
	_resetReloadForTests,
} from "./preloadGuard.js";

const SAFARI = new TypeError("Importing a module script failed.");
const CHROME_HOLIDAY = new TypeError(
	"Failed to fetch dynamically imported module: https://x.test/assets/jarvis/frontend/assets/holiday-worn-AbC123.js"
);
const CHROME_ROUTE = new TypeError(
	"Failed to fetch dynamically imported module: https://x.test/assets/jarvis/frontend/assets/MacrosView-AbC123.js"
);

function fire(handler, payload) {
	const event = { payload, preventDefault: vi.fn() };
	handler(event);
	return event;
}

describe("the holiday chunk matcher", () => {
	it("matches a holiday-* file name anywhere in the message, and nothing else", () => {
		expect(isHolidayChunk(CHROME_HOLIDAY)).toBe(true);
		expect(isHolidayChunk("error loading /assets/holiday-worn-x.js")).toBe(true);
		expect(isHolidayChunk(CHROME_ROUTE)).toBe(false);
		expect(isHolidayChunk(SAFARI)).toBe(false);
		expect(isHolidayChunk(undefined)).toBe(false);
		expect(isHolidayChunk({ message: "/assets/not-holiday-x.js" })).toBe(false);
	});
});

// Vite's own message when a route's stylesheet 404s after a redeploy (its preload helper).
const STALE_CSS = new Error(
	"Unable to preload CSS for /assets/jarvis/frontend/assets/ChatView-AbC123.css"
);

describe("the stale chunk matcher", () => {
	it("knows the script and the stylesheet failures of a stale tab", () => {
		expect(isChunkLoadError(CHROME_ROUTE)).toBe(true);
		expect(isChunkLoadError(SAFARI)).toBe(true);
		expect(isChunkLoadError(STALE_CSS)).toBe(true);
		expect(isChunkLoadError("Loading CSS chunk 12 failed")).toBe(true);
		expect(isChunkLoadError(new Error("something else"))).toBe(false);
		expect(isChunkLoadError(undefined)).toBe(false);
	});
});

describe("vite:preloadError", () => {
	let recover;
	let handler;
	beforeEach(() => {
		state.loading = false;
		state.sceneLoading = false;
		recover = vi.fn();
		handler = createPreloadErrorHandler({ isChunkLoadError, recover });
	});

	it("recovers a stale route chunk with one reload", () => {
		const event = fire(handler, CHROME_ROUTE);
		expect(event.preventDefault).toHaveBeenCalled();
		expect(recover).toHaveBeenCalledTimes(1);
	});

	it("leaves a holiday chunk alone when the message names it", () => {
		const event = fire(handler, CHROME_HOLIDAY);
		expect(event.preventDefault).not.toHaveBeenCalled();
		expect(recover).not.toHaveBeenCalled();
	});

	it("leaves Safari's nameless message alone while the holiday art is loading", () => {
		state.loading = true;
		expect(isHolidayPreloadError(SAFARI)).toBe(true);
		const event = fire(handler, SAFARI);
		expect(event.preventDefault).not.toHaveBeenCalled();
		expect(recover).not.toHaveBeenCalled();
	});

	it("leaves Safari's nameless message alone while a welcome scene is loading", () => {
		state.sceneLoading = true;
		expect(isHolidayPreloadError(SAFARI)).toBe(true);
		const event = fire(handler, SAFARI);
		expect(event.preventDefault).not.toHaveBeenCalled();
		expect(recover).not.toHaveBeenCalled();
	});

	it("still recovers Safari's message when the holiday art is not loading", () => {
		const event = fire(handler, SAFARI);
		expect(event.preventDefault).toHaveBeenCalled();
		expect(recover).toHaveBeenCalledTimes(1);
	});

	it("recovers a stale stylesheet the same way", () => {
		const event = fire(handler, STALE_CSS);
		expect(event.preventDefault).toHaveBeenCalled();
		expect(recover).toHaveBeenCalledTimes(1);
		expect(recover).toHaveBeenCalledWith(STALE_CSS);
	});

	it("lets the failure through when no reload is coming", () => {
		// The recover guard declined (it reloaded a moment ago, the chunk is really gone).
		// Swallowing the error would resolve the route to nothing ("Couldn't resolve
		// component") with no reload to fix it.
		recover.mockReturnValue(false);
		const event = fire(handler, CHROME_ROUTE);
		expect(recover).toHaveBeenCalledTimes(1);
		expect(event.preventDefault).not.toHaveBeenCalled();
	});

	it("ignores an event that is not a chunk failure", () => {
		const event = fire(handler, new Error("something else"));
		expect(event.preventDefault).not.toHaveBeenCalled();
		expect(recover).not.toHaveBeenCalled();
	});

	it("copes with an event with no payload", () => {
		expect(() => handler({ preventDefault: vi.fn() })).not.toThrow();
		expect(() => handler(undefined)).not.toThrow();
	});
});

describe("stale chunk reload guard", () => {
	const BUILD_A = "https://x.test/assets/jarvis/frontend/assets/index-AAAA1111.js";
	const BUILD_B = "https://x.test/assets/jarvis/frontend/assets/index-BBBB2222.js";
	const T0 = 1_000_000_000_000;
	let store;
	let storage;
	let location;

	beforeEach(() => {
		_resetReloadForTests();
		reporter.markStaleChunkReload.mockClear();
		reporter.markStaleChunkOffline.mockClear();
		reporter.reportStaleChunkUnrecovered.mockClear();
		store = {};
		storage = {
			getItem: (k) => (k in store ? store[k] : null),
			setItem: (k, v) => {
				store[k] = String(v);
			},
		};
		location = {
			pathname: "/jarvis/c/1",
			search: "",
			hash: "",
			assign: vi.fn(),
			reload: vi.fn(),
		};
	});

	const loads = () => location.assign.mock.calls.length + location.reload.mock.calls.length;

	// One page load in the same tab: the router boots at `at` (recording a recovery
	// landing), the module state is fresh (the reload flag is per page), and the returned
	// function is a stale chunk failure at `failAt`.
	function pageLoad({ entry, at, failAt = at, online = true }) {
		_resetReloadForTests();
		const env = (t) => ({
			storage,
			location,
			navigator: { onLine: online },
			entry,
			now: () => t,
		});
		noteRecoveryLanding(env(at));
		return (target = "/macros") => recoverFromStaleChunk(target, CHROME_ROUTE, env(failAt));
	}

	it("reloads a stale tab once onto the new build, stamping the build it left", () => {
		expect(pageLoad({ entry: BUILD_A, at: T0 })()).toBe(true);
		expect(location.assign).toHaveBeenCalledTimes(1);
		expect(location.assign).toHaveBeenCalledWith("/jarvis/macros");
		expect(JSON.parse(store[RELOAD_STAMP])).toEqual({ at: T0, from: BUILD_A });
		expect(reporter.markStaleChunkReload).toHaveBeenCalledTimes(1);
		expect(reporter.reportStaleChunkUnrecovered).not.toHaveBeenCalled();
	});

	it("the page the reload brings up records the build it actually loaded", () => {
		pageLoad({ entry: BUILD_A, at: T0 })();
		pageLoad({ entry: BUILD_B, at: T0 + 2_000 });
		expect(JSON.parse(store[RELOAD_STAMP])).toEqual({
			at: T0,
			from: BUILD_A,
			entry: BUILD_B,
			landed: T0 + 2_000,
		});
		// Only once: a later page load in the tab is not a recovery landing.
		pageLoad({ entry: BUILD_B, at: T0 + 90_000 });
		expect(JSON.parse(store[RELOAD_STAMP]).landed).toBe(T0 + 2_000);
	});

	it("declines when the reload landed on the same build and it fails again", () => {
		// The file is really missing (a half-finished build): reloading again would loop.
		// The page took a minute to fail again, far past the 15 s window.
		pageLoad({ entry: BUILD_A, at: T0 })();
		expect(pageLoad({ entry: BUILD_A, at: T0 + 2_000, failAt: T0 + 60_000 })()).toBe(false);
		expect(loads()).toBe(1);
		expect(reporter.reportStaleChunkUnrecovered).toHaveBeenCalledTimes(1);
		const ctx = reporter.reportStaleChunkUnrecovered.mock.calls[0][0];
		expect(ctx.message).toMatch(/same_build/);
		expect(ctx.message).toMatch(/MacrosView-AbC123\.js/);
	});

	it("declines on a new build that is itself missing the file, with no extra reload", () => {
		// Tab on A, deploy B lacks the chunk: the one reload lands on B and B fails after
		// 30 s. B is the build the reload brought, so a second reload would not help.
		pageLoad({ entry: BUILD_A, at: T0 })();
		expect(pageLoad({ entry: BUILD_B, at: T0 + 2_000, failAt: T0 + 30_000 })()).toBe(false);
		expect(loads()).toBe(1);
		expect(reporter.reportStaleChunkUnrecovered.mock.calls[0][0].message).toMatch(
			/same_build/
		);
	});

	it("a tab that reloaded on a transient failure recovers again after a later deploy", () => {
		// No deploy: the reload landed on A again and A worked. An hour later B ships and
		// the tab, still on A, is now really stale.
		pageLoad({ entry: BUILD_A, at: T0 })();
		expect(pageLoad({ entry: BUILD_A, at: T0 + 2_000, failAt: T0 + 3_600_000 })()).toBe(true);
		expect(loads()).toBe(2);
		expect(reporter.reportStaleChunkUnrecovered).not.toHaveBeenCalled();
	});

	it("without a recorded landing, compares with the build the reload left", () => {
		const fail = (entry) => {
			store[RELOAD_STAMP] = JSON.stringify({ at: T0, from: BUILD_A });
			_resetReloadForTests();
			return recoverFromStaleChunk("/macros", CHROME_ROUTE, {
				storage,
				location,
				navigator: { onLine: true },
				entry,
				now: () => T0 + 60_000,
			});
		};
		expect(fail(BUILD_A)).toBe(false);
		expect(fail(BUILD_B)).toBe(true);
	});

	it("keeps the 15 s window as a second bound", () => {
		store[RELOAD_STAMP] = JSON.stringify({ at: T0, from: BUILD_A });
		_resetReloadForTests();
		const fail = (entry, t) =>
			recoverFromStaleChunk("/macros", CHROME_ROUTE, {
				storage,
				location,
				navigator: { onLine: true },
				entry,
				now: () => t,
			});
		expect(fail(BUILD_B, T0 + 5_000)).toBe(false);
		// No entry to compare (and an older build's bare-number stamp): time alone decides.
		store[RELOAD_STAMP] = String(T0);
		expect(fail("", T0 + 5_000)).toBe(false);
		expect(fail("", T0 + 20_000)).toBe(true);
		expect(loads()).toBe(1);
	});

	it("declines offline, without stamping or reporting a stale build", () => {
		expect(pageLoad({ entry: BUILD_A, at: T0, online: false })()).toBe(false);
		expect(loads()).toBe(0);
		expect(store[RELOAD_STAMP]).toBeUndefined();
		expect(reporter.reportStaleChunkUnrecovered).not.toHaveBeenCalled();
		// The reporter is told, so the outage's chunk failures are not sent on reconnect.
		expect(reporter.markStaleChunkOffline).toHaveBeenCalledTimes(1);
		// Back online, the same tab still recovers.
		expect(pageLoad({ entry: BUILD_A, at: T0 + 1_000 })()).toBe(true);
	});

	it("declines when it cannot stamp, since nothing would stop a loop", () => {
		storage.setItem = () => {
			throw new Error("QuotaExceededError");
		};
		expect(pageLoad({ entry: BUILD_A, at: T0 })()).toBe(false);
		expect(loads()).toBe(0);
		expect(reporter.reportStaleChunkUnrecovered.mock.calls[0][0].message).toMatch(
			/no_storage/
		);
	});

	it("never loops across repeated errors on a build whose file is gone", () => {
		let at = T0;
		for (let load = 0; load < 5; load++) {
			const recover = pageLoad({ entry: BUILD_A, at, failAt: at + 50_000 });
			// Several failures per page (vite:preloadError, then router.onError).
			recover();
			recover("/files");
			at += 60_000;
		}
		expect(loads()).toBe(1);
		expect(reporter.markStaleChunkReload).toHaveBeenCalledTimes(1);
	});

	it("a second failure while the reload is under way neither reloads nor reports", () => {
		const recover = pageLoad({ entry: BUILD_A, at: T0 });
		expect(recover()).toBe(true);
		expect(recover("/files")).toBe(true);
		expect(loads()).toBe(1);
		expect(reporter.reportStaleChunkUnrecovered).not.toHaveBeenCalled();
	});

	it("reloads the current page when no target is known", () => {
		pageLoad({ entry: BUILD_A, at: T0 })(null);
		expect(location.reload).toHaveBeenCalledTimes(1);
		expect(location.assign).not.toHaveBeenCalled();
	});

	it("reloads instead of assigning when the target differs only by its hash", () => {
		// assign() to the same path with another hash only scrolls: the tab would stay stale.
		pageLoad({ entry: BUILD_A, at: T0 })("/c/1#overview");
		expect(location.reload).toHaveBeenCalledTimes(1);
		expect(location.assign).not.toHaveBeenCalled();
	});

	it("reads the entry from the page's module script", () => {
		document.body.innerHTML = `<script type="module" crossorigin src="${BUILD_A}"></script>`;
		expect(currentEntry()).toBe(BUILD_A);
		document.body.innerHTML = "";
		expect(currentEntry()).toBe("");
	});
});

describe("router wiring", () => {
	it("registers the guarded handler for vite:preloadError", () => {
		const src = fs.readFileSync(path.resolve(__dirname, "index.js"), "utf8");
		expect(src).toMatch(
			/addEventListener\(\s*"vite:preloadError",\s*createPreloadErrorHandler\(\{[\s\S]*?isChunkLoadError: _isChunkLoadError/
		);
		// Both entry points reload through the guard, and hand it the failure to report.
		expect(src).toMatch(
			/recover: \(payload\) => recoverFromStaleChunk\(_pendingTarget, payload\)/
		);
		expect(src).toMatch(
			/recoverFromStaleChunk\(\(to && to\.fullPath\) \|\| _pendingTarget, error\)/
		);
		expect(src).not.toMatch(/location\.assign/);
		// The page a recovery reload brings up records its build before any route loads.
		expect(src).toMatch(/^noteRecoveryLanding\(\);$/m);
		// One listener only: a second, unguarded one would reload the page anyway.
		expect(src.match(/addEventListener\(\s*"vite:preloadError"/g).length).toBe(1);
	});
});
