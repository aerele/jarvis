import { describe, expect, it } from "vitest";
import fixtures from "./paymentCalendarV2Fixtures.json";
import { expandFixture, stubRequest } from "./paymentCalendarV2Stub";

// Contract section 13: F01-F08, F10-F33, F40-F58, F60-F69.
const range = (from, to) =>
	Array.from({ length: to - from + 1 }, (_, i) => "F" + String(from + i).padStart(2, "0"));
const CONTRACT_IDS = [...range(1, 8), ...range(10, 33), ...range(40, 58), ...range(60, 69)];

describe("contract fixtures", () => {
	it("holds exactly the 61 fixtures of section 13", () => {
		expect(Object.keys(fixtures).sort()).toEqual(CONTRACT_IDS);
	});

	it.each(CONTRACT_IDS)("expands %s with every $base resolved", (id) => {
		const seen = [];
		for (let key = id; fixtures[key]?.$base; key = fixtures[key].$base) {
			expect(fixtures[fixtures[key].$base], `${key} points at a missing base`).toBeDefined();
			expect(seen).not.toContain(key);
			seen.push(key);
		}
		const result = expandFixture(id);
		expect(result).not.toHaveProperty("$base");
		expect(typeof result.ok).toBe("boolean");
	});
});

describe("stub switches", () => {
	const company = "Aerele Demo Pvt Ltd";

	it("answers a page read with the error fixture, and a list read with its own set of errors", () => {
		expect(stubRequest("get_overview", { company }, "F66")).toEqual(expandFixture("F66"));
		expect(stubRequest("get_calendar", { company, ym: "2026-12" }, "F62")).toEqual(
			expandFixture("F62")
		);
		// F64 (rate limit) is an export error: the page and the list still load.
		expect(stubRequest("get_overview", { company }, "F64").ok).toBe(true);
		expect(
			stubRequest("get_list", { company, kind: "adjustments", side: "receivable" }, "F64").ok
		).toBe(true);
		expect(
			stubRequest("export_list", { company, kind: "adjustments", side: "receivable" }, "F64")
		).toEqual(expandFixture("F64"));
	});

	it("follows the page fixture with a list that belongs to it", () => {
		const preparing = stubRequest(
			"get_list",
			{ company, kind: "day", side: "payable", view: "due", date: "2026-12-05" },
			"F11"
		);
		expect(preparing.data.open_state).toBe("preparing");
		const calculating = stubRequest(
			"get_list",
			{ company, kind: "day", side: "payable", view: "due", date: "2026-12-05" },
			"F13"
		);
		expect(calculating.data.state).toBe("calculating");
	});

	it("filters the company list by the search text", () => {
		const { rows } = stubRequest("list_companies", { txt: "aerele" }, "").data;
		expect(rows.length).toBeGreaterThan(0);
		expect(rows.every((row) => row.name.toLowerCase().includes("aerele"))).toBe(true);
		expect(stubRequest("list_companies", { txt: "no such company" }, "").data.rows).toEqual(
			[]
		);
	});
});
