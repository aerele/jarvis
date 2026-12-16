import { describe, expect, it } from "vitest";
import { relativeTime } from "@/lib/relativeTime";

const NOW = new Date(2026, 11, 16, 15, 0, 0).getTime(); // 16 Dec 2026, 15:00 local
const ago = (ms) => NOW - ms;
const m = 60 * 1000;
const h = 60 * m;

describe("relativeTime", () => {
	// Break: a bucket boundary reads wrong ("0 minutes ago", "60 minutes ago", plural of 1).
	it.each([
		[ago(0), "Just now"],
		[ago(59 * 1000), "Just now"],
		[NOW + 5000, "Just now"],
		[ago(60 * 1000), "1 minute ago"],
		[ago(5 * m), "5 minutes ago"],
		[ago(59 * m), "59 minutes ago"],
		[ago(60 * m), "1 hour ago"],
		[ago(2 * h + 5 * m), "2 hours ago"],
		[ago(23 * h), "23 hours ago"],
		[new Date(2026, 11, 15, 9, 0).getTime(), "Yesterday"],
		[new Date(2026, 11, 14, 23, 0).getTime(), "14 Dec"],
		[new Date(2026, 5, 3, 9, 0).getTime(), "3 Jun"],
		[new Date(2025, 11, 16, 9, 0).getTime(), "16 Dec 2025"],
	])("%s -> %s", (ms, text) => {
		expect(relativeTime(ms, NOW)).toBe(text);
	});

	// Break: an empty stamp prints "NaN" or "Just now" under a message with no time.
	it("gives nothing for no time", () => {
		expect(relativeTime(null, NOW)).toBe("");
		expect(relativeTime(0, NOW)).toBe("");
		expect(relativeTime(NaN, NOW)).toBe("");
	});

	// Break: just after midnight a message from 23:30 is called "Just now"/"Yesterday" wrongly.
	it("calls a message from before midnight but under a day ago by hours", () => {
		const now = new Date(2026, 11, 16, 0, 30).getTime();
		expect(relativeTime(new Date(2026, 11, 15, 23, 0).getTime(), now)).toBe("1 hour ago");
	});
});
