import { describe, it, expect } from "vitest";
import { scanIsStale } from "./steps";

describe("scanIsStale", () => {
	const now = new Date("2026-12-14T12:00:00").getTime();
	it("reads again when the scan is over a day old or missing", () => {
		expect(scanIsStale("", now)).toBe(true);
		expect(scanIsStale("2026-12-12 09:00:00", now)).toBe(true);
	});
	it("keeps a scan from today", () => {
		expect(scanIsStale("2026-12-14 08:00:00", now)).toBe(false);
	});
});
