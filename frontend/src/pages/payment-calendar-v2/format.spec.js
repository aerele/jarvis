import { describe, expect, it, vi } from "vitest";
import { expandFixture } from "@/api/paymentCalendarV2Stub";
import { paymentFormatter } from "./format";
import { monthDates, weekDates } from "./calendarDates";
import { canOpenList, openFigure } from "./figures";

const formats = expandFixture("F02").data.formats;
const variants = expandFixture("F05").data.formats;
const englishVariants = { ...variants, language: { intl_chain: ["not_a_locale", "en"] } };

describe("Payment Calendar v2 display", () => {
	it("uses Frappe grouping, decimal precision, and symbol rules", () => {
		expect(paymentFormatter(formats, "INR").money("123456789012345.22")).toBe(
			"₹12,34,56,78,90,12,345.22"
		);
		expect(paymentFormatter(englishVariants, "EUR").money("1200.225")).toBe("1.200,23\u00a0€");
		expect(paymentFormatter(englishVariants, "CHF").money("1200.2")).toBe("CHF\u00a01'200.20");
		expect(paymentFormatter(englishVariants, "JPY").money("-1200.5")).toBe("−¥1,201");
		expect(paymentFormatter(englishVariants, "KWD").money("1200.2")).toBe("KD\u00a01,200.200");
		expect(paymentFormatter(englishVariants, "USD").money("1200.2")).toBe("1,200.20");
		expect(paymentFormatter(englishVariants, "USD").money(null)).toBe("Hidden");
	});

	it("uses Indian compact units only for the Indian format and uses the currency's decimal mark", () => {
		expect(paymentFormatter(formats, "INR").money("142350.21", { compact: true })).toBe(
			"₹1.42L"
		);
		expect(paymentFormatter(formats, "INR").money("10700000.00", { compact: true })).toBe(
			"₹1.07Cr"
		);
		expect(
			paymentFormatter(englishVariants, "EUR").money("1423500.21", { compact: true })
		).toBe("1,42M\u00a0€");
	});

	it("uses the supplied site wall time and week start", () => {
		const format = paymentFormatter(formats, "INR");
		expect(format.stamp({ at: "2026-12-05T13:08:00", is_today: true })).toBe("13:08");
		expect(format.stamp({ at: "2026-12-04T20:08:00", is_today: false })).toMatch(/Dec.*20:08/);
		expect(format.date("2026-12-05")).toBe("05-12-2026");
		expect(weekDates("2026-12-01", "Monday")).toEqual([
			"2026-11-30",
			"2026-12-01",
			"2026-12-02",
			"2026-12-03",
			"2026-12-04",
			"2026-12-05",
			"2026-12-06",
		]);
		expect(monthDates("2026-12", "Sunday")[0]).toBe("2026-11-29");
	});

	it("gives masks precedence over preparation and keeps updating balances distinct from zero", () => {
		const format = paymentFormatter(formats, "INR");
		const updating = expandFixture("F20").data;
		expect(openFigure(updating.days[4].payable, updating, "payable", format).text).toContain(
			"+ updating"
		);
		expect(
			openFigure(updating.days[4].payable, updating, "payable", format, { tile: true }).text
		).toBe("Updating…");
		const preparing = expandFixture("F25").data;
		expect(openFigure(preparing.days[4].payable, preparing, "payable", format).text).toBe(
			"Preparing…"
		);
		const masked = expandFixture("F27").data;
		expect(
			openFigure(
				masked.days[4].payable,
				{ ...masked, open_state: "preparing" },
				"payable",
				format
			).text
		).toBe("Hidden");
	});

	it("uses returned set visibility to enable lists without guessing mask coverage", () => {
		const request = { kind: "day", side: "payable" };
		expect(canOpenList(request, expandFixture("F32").data)).toBe(true);
		expect(canOpenList(request, expandFixture("F33").data)).toBe(false);
		const overview = expandFixture("F19").data;
		expect(
			canOpenList({ kind: "open_bucket", side: "payable", bucket: "overdue" }, overview)
		).toBe(false);
		expect(canOpenList({ kind: "adjustments", side: "payable" }, overview)).toBe(true);
	});
});

describe("Payment Calendar v2 formatter: the one display rules", () => {
	const inr = paymentFormatter(formats, "INR");

	it("writes a minus as U+2212 and gives a figure that rounds to zero no sign", () => {
		expect(inr.money("-1234.50")).toBe("\u2212₹1,234.50");
		expect(inr.money("-0.004")).toBe("₹0.00");
		expect(inr.money("0.004", { signed: true })).toBe("₹0.00");
		expect(inr.money("0.005", { signed: true })).toBe("+₹0.01");
		expect(inr.money("-0.005")).toBe("\u2212₹0.01");
		expect(inr.money("-5.00", { absolute: true })).toBe("₹5.00");
	});

	it("picks the compact scale after rounding, so 99,99,999.6 reads 1Cr and not 100L", () => {
		expect(inr.money("9999999.60", { compact: true })).toBe("₹1Cr");
		expect(inr.money("9999400.00", { compact: true })).toBe("₹99.99L");
		expect(inr.money("99999.60", { compact: true })).toBe("₹1L");
		expect(inr.money("99999.40", { compact: true })).toBe("₹99,999");
	});

	it("keeps decimals below 1,000 and rounds whole units from 1,000 in compact form", () => {
		expect(inr.money("999.50", { compact: true })).toBe("₹999.50");
		expect(inr.money("1234.56", { compact: true })).toBe("₹1,235");
		expect(inr.money("-12.30", { compact: true })).toBe("\u2212₹12.30");
	});

	it("does not fail on a currency block with no group sizes or a size of zero", () => {
		const block = { ...formats.currency.INR };
		delete block.group_sizes;
		expect(paymentFormatter({ currency: { INR: block } }, "INR").money("1234567.5")).toBe(
			"₹1234567.50"
		);
		const zero = { ...block, group_sizes: [0] };
		expect(paymentFormatter({ currency: { INR: zero } }, "INR").money("1234567.5")).toBe(
			"₹1234567.50"
		);
	});

	it("reads extra currency blocks that the list payload sends", () => {
		const usd = { ...formats.currency.INR, symbol: "$", group_sizes: [3] };
		expect(paymentFormatter(formats, "USD", { USD: usd }).money("1234.5")).toBe("$1,234.50");
		expect(paymentFormatter(formats, "USD").money("1")).toBe("Unavailable");
	});

	it("writes no date for text that is not a real date", () => {
		for (const bad of [
			"2026-02-30",
			"2026-13-01",
			"26-12-05",
			"",
			null,
			undefined,
			"2026-12-5",
		]) {
			expect(inr.date(bad)).toBe("");
			expect(inr.reportDate(bad)).toBe("");
		}
		expect(inr.stamp({ at: "not a date" })).toBe("");
		expect(inr.stamp(null)).toBe("");
	});

	it("writes a stamp in 12 hour time when the site format has an h", () => {
		const twelve = paymentFormatter(
			{ ...formats, date: { ...formats.date, time_format: "hh:mm a" } },
			"INR"
		);
		expect(twelve.stamp({ at: "2026-12-05T13:08:00", is_today: true })).toMatch(/0?1:08/);
	});

	it("builds each Intl object once", () => {
		const spy = vi.spyOn(Intl, "NumberFormat");
		const probe = { ...formats, language: { intl_chain: ["en-IN"] } };
		for (let index = 0; index < 50; index++) paymentFormatter(probe, "INR").money("1.00");
		expect(spy.mock.calls.length).toBeLessThanOrEqual(2);
		spy.mockRestore();
	});

	it("uses the date format of the site, and a plain Intl date when options are given", () => {
		expect(inr.date("2026-12-05")).toBe("05-12-2026");
		expect(inr.date("2026-12-05", { month: "long", year: "numeric" })).toBe("December 2026");
	});
});
