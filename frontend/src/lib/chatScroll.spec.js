import { describe, it, expect } from "vitest";
import {
	isUpwardTouch,
	isUpwardWheel,
	needsJumpArrow,
	readerScroll,
	shouldFollowBottom,
} from "./chatScroll";

// Stick-to-bottom: a pinned reader follows the newest text, streaming or not; only the
// reader's own upward move unpins, and only their own scroll near the bottom re-pins.
describe("shouldFollowBottom", () => {
	it("follows a pinned reader, also while the reply streams", () => {
		expect(shouldFollowBottom({ pinned: true })).toBe(true);
	});
	it("never follows a reader who scrolled up", () => {
		expect(shouldFollowBottom({ pinned: false })).toBe(false);
	});
});

describe("readerScroll", () => {
	it("unpins on a small upward move near the bottom", () => {
		expect(
			readerScroll({ top: 1000, height: 2000 }, { top: 980, height: 2000, distance: 20 })
		).toBe(false);
	});
	it("does not unpin when a shrink clamps scrollTop (the app moved, not the reader)", () => {
		expect(
			readerScroll({ top: 1000, height: 2000 }, { top: 900, height: 1900, distance: 0 })
		).toBe(true);
	});
	it("re-pins when the reader scrolls back down near the bottom", () => {
		expect(
			readerScroll({ top: 500, height: 2000 }, { top: 960, height: 2000, distance: 40 })
		).toBe(true);
	});
	it("leaves the pin alone when scrolling down far from the bottom", () => {
		expect(
			readerScroll({ top: 100, height: 3000 }, { top: 400, height: 3000, distance: 1800 })
		).toBe(null);
	});
	it("stays pinned when text grows below a pinned reader (scrollTop unchanged)", () => {
		expect(
			readerScroll({ top: 1000, height: 2000 }, { top: 1000, height: 2400, distance: 0 })
		).toBe(true);
	});
});

describe("upward input", () => {
	it("reads a wheel up as upward and a wheel down as not", () => {
		expect(isUpwardWheel({ deltaY: -30 })).toBe(true);
		expect(isUpwardWheel({ deltaY: 30 })).toBe(false);
	});
	it("reads a finger dragged down the screen as scrolling up", () => {
		expect(isUpwardTouch(300, 340)).toBe(true);
		expect(isUpwardTouch(300, 260)).toBe(false);
		expect(isUpwardTouch(null, 340)).toBe(false);
	});
});

describe("needsJumpArrow", () => {
	it("is hidden when the thread does not overflow, wherever scrollTop is", () => {
		expect(needsJumpArrow({ scrollHeight: 600, clientHeight: 800, scrollTop: 0 })).toBe(false);
		expect(needsJumpArrow({ scrollHeight: 800, clientHeight: 800, scrollTop: 0 })).toBe(false);
	});

	it("is hidden when overflowing but within the threshold of the bottom", () => {
		expect(needsJumpArrow({ scrollHeight: 1500, clientHeight: 800, scrollTop: 700 })).toBe(
			false
		);
		expect(needsJumpArrow({ scrollHeight: 1500, clientHeight: 800, scrollTop: 600 })).toBe(
			false
		);
	});

	it("shows when overflowing and scrolled up past the threshold", () => {
		expect(needsJumpArrow({ scrollHeight: 1500, clientHeight: 800, scrollTop: 100 })).toBe(
			true
		);
	});
});
