import fs from "node:fs";
import path from "node:path";
import { describe, it, expect, vi, beforeEach } from "vitest";

const state = vi.hoisted(() => ({ loading: false, sceneLoading: false }));
vi.mock("@/lib/holidayWorn", () => ({ isHolidayLoading: () => state.loading }));
vi.mock("@/lib/holidayScenes", () => ({ isSceneLoading: () => state.sceneLoading }));

import {
	createPreloadErrorHandler,
	isChunkLoadError,
	isHolidayChunk,
	isHolidayPreloadError,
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

describe("router wiring", () => {
	it("registers the guarded handler for vite:preloadError", () => {
		const src = fs.readFileSync(path.resolve(__dirname, "index.js"), "utf8");
		expect(src).toMatch(
			/addEventListener\(\s*"vite:preloadError",\s*createPreloadErrorHandler\(\{[\s\S]*?isChunkLoadError: _isChunkLoadError/,
		);
		// One listener only: a second, unguarded one would reload the page anyway.
		expect(src.match(/addEventListener\(\s*"vite:preloadError"/g).length).toBe(1);
	});
});
