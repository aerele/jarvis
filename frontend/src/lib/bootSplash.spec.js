import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import {
	hideBootSplash,
	hideBootSplashWhenReady,
	takeFirstLoad,
	resetFirstLoad,
} from "./bootSplash";

const addSplash = () => {
	document.body.innerHTML = '<div id="jv-splash"><i></i></div><div id="app"></div>';
	return document.getElementById("jv-splash");
};
const win = (reduced) => ({
	matchMedia: () => ({ matches: reduced }),
	requestAnimationFrame: (f) => f(),
});

beforeEach(() => vi.useFakeTimers());
afterEach(() => vi.useRealTimers());

describe("boot splash removal", () => {
	it("fades out in well under 150 ms, then leaves the DOM", () => {
		const el = addSplash();
		hideBootSplash(document, win(false));
		expect(el.classList.contains("jv-splash-out")).toBe(true);
		expect(document.getElementById("jv-splash")).not.toBeNull();
		vi.advanceTimersByTime(250);
		expect(document.getElementById("jv-splash")).toBeNull();
	});

	it("is gone at once with reduced motion", () => {
		addSplash();
		hideBootSplash(document, win(true));
		expect(document.getElementById("jv-splash")).toBeNull();
	});

	it("does nothing when there is no splash", () => {
		document.body.innerHTML = "";
		expect(() => hideBootSplash(document, win(false))).not.toThrow();
	});

	it("waits for the first route before it goes", async () => {
		const el = addSplash();
		let ready;
		const router = { isReady: () => new Promise((r) => (ready = r)) };
		hideBootSplashWhenReady(router, document, win(true));
		await Promise.resolve();
		expect(document.body.contains(el)).toBe(true);
		ready();
		await vi.advanceTimersByTimeAsync(0);
		expect(document.body.contains(el)).toBe(false);
	});

	it("still goes when the first route fails", async () => {
		const el = addSplash();
		hideBootSplashWhenReady(
			{ isReady: () => Promise.reject(new Error("x")) },
			document,
			win(true)
		);
		await vi.advanceTimersByTimeAsync(0);
		expect(document.body.contains(el)).toBe(false);
	});

	it("only the first chat view of a page load starts its skeleton at once", () => {
		resetFirstLoad();
		expect(takeFirstLoad()).toBe(true);
		expect(takeFirstLoad()).toBe(false);
	});
});
