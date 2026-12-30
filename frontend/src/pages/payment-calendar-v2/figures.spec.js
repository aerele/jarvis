import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { mount } from "@vue/test-utils";
import { parse } from "postcss";
import { describe, expect, it } from "vitest";
import { expandFixture } from "@/api/paymentCalendarV2Stub";
import AboutReport from "./AboutReport.vue";
import CalendarDetails from "./CalendarDetails.vue";
import CalendarGrid from "./CalendarGrid.vue";
import CalendarHeadlines from "./CalendarHeadlines.vue";
import { weekDates } from "./calendarDates";
import { dayAriaLabel } from "./dayAriaLabel";
import { paymentFormatter } from "./format";
import { canOpenList, emptyDay, emptyMonth, masked, openFigure, openReason } from "./figures";

const formats = expandFixture("F02").data.formats;
const format = paymentFormatter(formats, "INR");
const calendar = (id) => expandFixture(id).data;
const read = (path) => readFileSync(fileURLToPath(new URL(path, import.meta.url)), "utf8");

function grid(book, props = {}) {
	return mount(CalendarGrid, {
		props: {
			book,
			books: [book],
			selected: "2026-12-05",
			today: "2026-12-05",
			ym: "2026-12",
			week: [],
			display: "month",
			basis: "grand",
			format,
			firstWeekday: "Monday",
			canPrev: true,
			canNext: true,
			todayEnabled: true,
			...props,
		},
	});
}

describe("calendar grid", () => {
	it("shows the scroll cue only in the month grid", async () => {
		const wrapper = grid(calendar("F26"));
		const hint = wrapper.get(".pcal2-month-scroll-hint");
		expect(hint.text()).toBe("Scroll sideways to see all days.");
		expect(hint.attributes("aria-hidden")).toBe("true");
		await wrapper.setProps({ display: "week" });
		expect(wrapper.find(".pcal2-month-scroll-hint").exists()).toBe(false);
		wrapper.unmount();
	});

	it("reserves the scroll cue space while the month is loading", async () => {
		const wrapper = grid(undefined);
		const hint = wrapper.get(".pcal2-month-scroll-hint");
		expect(hint.isVisible()).toBe(false);
		const book = { days: [] };
		await wrapper.setProps({ book, books: [book] });
		expect(wrapper.get(".pcal2-month-scroll-hint").element).toBe(hint.element);
		expect(hint.element.style.visibility).toBe("");
		wrapper.unmount();
	});

	it.each([
		["2026-12", 35],
		["2026-08", 42],
		["2027-02", 35],
	])("keeps the same day boxes before and after the month %s loads", async (ym, cells) => {
		const wrapper = grid(undefined, { ym });
		const calendar = wrapper.get(".pcal2-cal");
		const status = wrapper.get('[role="status"]');
		const scroller = calendar.get(".pcal2-month-scroll");
		const skeleton = scroller.get(".pcal2-cal-grid.pcal2-skeleton-grid");
		const weekdays = skeleton.findAll(".pcal2-wd").map((label) => label.text());
		expect(weekdays).toHaveLength(7);
		expect(calendar.attributes("aria-busy")).toBe("true");
		expect(status.text()).toBe("Loading the calendar…");
		expect(status.classes()).toContain("sr-only");
		expect(status.attributes("aria-live")).toBe("polite");
		expect(status.element.closest('[aria-busy="true"]')).toBeNull();
		expect(scroller.attributes("aria-hidden")).toBe("true");
		expect(scroller.attributes("tabindex")).toBe("-1");
		expect(skeleton.findAll(".pcal2-day.pcal2-skeleton-day")).toHaveLength(cells);
		expect(skeleton.findAll(".pcal2-skeleton-mark.pcal2-dn")).toHaveLength(cells);
		expect(skeleton.findAll(".pcal2-skeleton-day-bar")).toHaveLength(cells * 2);

		const book = { days: [] };
		await wrapper.setProps({ book, books: [book] });
		expect(calendar.attributes("aria-busy")).toBe("false");
		expect(status.text()).toBe("");
		expect(scroller.attributes("aria-hidden")).toBeUndefined();
		expect(calendar.find(".pcal2-skeleton-grid").exists()).toBe(false);
		expect(calendar.findAll(".pcal2-cal-grid .pcal2-day")).toHaveLength(cells);
		expect(calendar.findAll(".pcal2-wd").map((label) => label.text())).toEqual(weekdays);
		wrapper.unmount();
	});

	it.each(["Sunday", "Monday"])(
		"keeps the month headers for a %s start",
		async (firstWeekday) => {
			const wrapper = grid(undefined, { firstWeekday: undefined });
			const headers = () => wrapper.findAll(".pcal2-wd").map((label) => label.text());
			expect(headers()).toEqual(Array(7).fill(""));

			await wrapper.setProps({ firstWeekday });
			const loadingHeaders = headers();
			expect(loadingHeaders[0]).toBe(firstWeekday.slice(0, 3));

			const book = { days: [] };
			await wrapper.setProps({ book, books: [book] });
			expect(headers()).toEqual(loadingHeaders);
			wrapper.unmount();
		}
	);

	it.each(["Sunday", "Monday"])(
		"keeps the week headers for a %s start",
		async (firstWeekday) => {
			const book = calendar("F20");
			const week = weekDates("2026-12-09", firstWeekday);
			const wrapper = grid(undefined, {
				display: "week",
				week: weekDates("2026-12-09"),
				firstWeekday: undefined,
			});
			const headers = () =>
				wrapper.findAll(".pcal2-day-week .pcal2-day-heading .pcal2-day-weekday");
			const skeleton = wrapper.get(".pcal2-week-grid.pcal2-skeleton-grid");
			expect(skeleton.attributes("aria-hidden")).toBe("true");
			expect(skeleton.findAll(".pcal2-day.pcal2-day-week.pcal2-skeleton-day")).toHaveLength(
				7
			);
			expect(skeleton.findAll("button")).toHaveLength(0);
			expect(headers()).toHaveLength(7);
			expect(headers().every((label) => label.classes("invisible"))).toBe(true);

			await wrapper.setProps({ firstWeekday, week });
			expect(headers()).toHaveLength(7);
			expect(headers().some((label) => label.classes("invisible"))).toBe(false);
			const loadingHeaders = headers().map((label) => label.text());
			expect(loadingHeaders[0]).toBe(firstWeekday.slice(0, 3));

			await wrapper.setProps({ book, books: [book] });
			const loaded = wrapper.get(".pcal2-week-grid");
			expect(loaded.attributes("aria-hidden")).toBeUndefined();
			expect(loaded.findAll("button.pcal2-day.pcal2-day-week")).toHaveLength(7);
			expect(headers().map((label) => label.text())).toEqual(loadingHeaders);
			wrapper.unmount();
		}
	);

	it.each([
		["F20", (book) => book.days.find((day) => day.receivable.count > 0)],
		["F26", (book) => book.days.find((day) => day.payable.count > 0)],
		["F27", (book) => book.days[4]],
		["F30", (book) => book.days[4]],
	])(
		"keeps the visible figures and balance tint in both views for %s",
		async (fixture, findDay) => {
			const book = calendar(fixture);
			const { date } = findDay(book);
			const wrapper = grid(book, {
				ym: date.slice(0, 7),
				selected: date,
				week: weekDates(date, "Monday"),
			});
			const tileSelector = `button.pcal2-day[data-date="${date}"]`;
			const monthTile = wrapper.get(tileSelector);
			const monthText = monthTile.text();
			const tint = monthTile.attributes("data-balance");
			const label = monthTile.attributes("aria-label");
			if (fixture === "F20") expect(tint).toMatch(/^(positive|negative|balanced)$/);

			await wrapper.setProps({ display: "week" });
			const weekTile = wrapper.get(`.pcal2-week-grid ${tileSelector}`);
			expect(weekTile.classes()).toContain("pcal2-day-week");
			const weekday = weekTile.get(".pcal2-day-weekday").text();
			expect(weekday).toBe(format.date(date, { weekday: "short" }));
			expect(weekTile.text().replace(weekday, "")).toBe(monthText);
			expect(weekTile.attributes("data-balance")).toBe(tint);
			expect(weekTile.attributes("aria-label")).toBe(label);
			wrapper.unmount();
		}
	);

	it.each([
		["123.00", "positive", "+"],
		["-123.00", "negative", "−"],
		["0.00", "balanced", "₹0.00"],
	])("retains the direction labels and the sign of a %s net", (amount, polarity, sign) => {
		const book = calendar("F20");
		const day = book.days.find((day) => day.receivable?.count > 0);
		day.difference.grand = amount;
		const wrapper = grid(book);
		const tile = wrapper.get(`.pcal2-day[data-date="${day.date}"]`);
		expect(tile.get('.pcal2-tile-balance[data-side="receivable"]').text()).toContain(
			"Receive"
		);
		expect(tile.get('.pcal2-tile-balance[data-side="payable"]').text()).toContain("Pay");
		expect(tile.get(".pcal2-tile-net").attributes("data-balance")).toBe(polarity);
		expect(tile.get(".pcal2-tile-net-label").text()).toBe("Net");
		expect(tile.get(".pcal2-tile-amount").text()).toContain(sign);
		wrapper.unmount();
	});

	it("applies incoming, outgoing and net ink to day and headline amounts", async () => {
		const book = calendar("F20");
		const day = book.days.find((day) => day.receivable.count > 0 && day.payable.count > 0);
		const overview = expandFixture("F10").data;
		// Zero overdue totals leave the side inks visible without the amber warning override.
		overview.cards.receivable.total = "0.00";
		overview.cards.payable.total = "0.00";
		const tiles = grid(book);
		const headlines = mount(CalendarHeadlines, {
			props: { overview, book, basis: "grand", ym: "2026-12", format },
		});
		const root = document.createElement("div");
		root.className = "pcal-v2";
		root.append(tiles.element, headlines.element);
		const style = document.createElement("style");
		// jsdom can apply the base rules without the container queries.
		style.textContent = parse(read("./paymentCalendarV2.css"))
			.nodes.filter((node) => node.type === "rule")
			.join("\n");
		document.head.append(style);
		document.body.append(root);
		const expectInk = (amount, ink, fallback = ", var(--pc-text-2)") => {
			expect(getComputedStyle(amount.element).color).toBe(
				`var(--pcal2-amount-ink${fallback})`
			);
			const owner = getComputedStyle(amount.element.parentElement);
			expect(owner.getPropertyValue("--pcal2-amount-ink")).toBe(ink);
		};
		try {
			const tileSelector = `.pcal2-day[data-date="${day.date}"]`;
			for (const [side, ink] of [
				["receivable", "var(--pc-in-ink)"],
				["payable", "var(--pc-out-ink)"],
			]) {
				const selector = `[data-side="${side}"]`;
				expectInk(tiles.get(`${tileSelector} .pcal2-tile-balance${selector} b`), ink, "");
				expectInk(headlines.get(`.pcal2-headline-card${selector} strong`), ink);
			}
			for (const [grand, balance, ink] of [
				["123.00", "positive", "var(--pc-net-pos-ink)"],
				["-123.00", "negative", "var(--pc-net-neg-ink)"],
				["0.00", "balanced", ""],
			]) {
				const next = {
					...book,
					month: { ...book.month, difference: { grand } },
					days: [{ ...day, difference: { grand } }],
				};
				await tiles.setProps({ book: next, books: [next] });
				await headlines.setProps({ book: next });
				const selector = `[data-balance="${balance}"]`;
				expectInk(
					tiles.get(`${tileSelector} .pcal2-tile-net${selector} .pcal2-tile-amount`),
					ink
				);
				expectInk(headlines.get(`.pcal2-headline-card${selector} strong`), ink);
			}
		} finally {
			tiles.unmount();
			headlines.unmount();
			root.remove();
			style.remove();
		}
	});
});

it("explains the customer and supplier access rule in About This Report", () => {
	const wrapper = mount(AboutReport);
	expect(wrapper.get("details").text()).toContain(
		"Items of a customer or supplier that you cannot open are not shown."
	);
	wrapper.unmount();
});

describe("masked figures (contract 4.1 and 4.2)", () => {
	it("reads the hidden map: a figure id with a non-empty list of doctypes", () => {
		const access = { payable: { hidden: { posting_basis: ["Journal Entry"], net: [] } } };
		expect(masked(access, "payable", "posting_basis")).toBe(true);
		expect(masked(access, "payable", "net")).toBe(false);
		expect(masked(access, "payable", "grand")).toBe(false);
		expect(masked(access, "receivable", "posting_basis")).toBe(false);
		// The old list form is not part of the final contract.
		expect(masked({ payable: { hidden: ["net"] } }, "payable", "net")).toBe(false);
	});

	it("shows the masked state for a null figure and never turns it into zero", () => {
		const book = calendar("F28");
		const day = book.days[4];
		expect(day.payable.net).toBeNull();
		expect(day.payable.tax).toBeNull();
		expect(format.money(day.payable.net)).toBe("Hidden");
		expect(format.money(day.payable.tax)).toBe("Hidden");
		expect(format.money(day.difference.net)).toBe("Hidden");
		expect(format.money(day.payable.grand)).not.toBe("Hidden");
		expect(format.money("0.00")).toBe("₹0.00");
	});

	it("shows Hidden for Net Total and Taxes in Day Details and does not work out the tax from G and N", () => {
		const book = { ...calendar("F28"), view: "posting" };
		const sheet = mount(CalendarDetails, {
			props: {
				kind: "day",
				date: book.days[4].date,
				ym: "2026-12",
				book,
				basis: "net",
				view: "posting",
				format,
			},
			global: { stubs: { teleport: true } },
		});
		const rows = Object.fromEntries(
			[...sheet.element.querySelector(".pcal2-card").querySelectorAll("dl > div")].map(
				(row) => [
					row.querySelector("dt").textContent,
					row.querySelector("dd").textContent.trim(),
				]
			)
		);
		expect(rows["Net Total"]).toBe("Hidden");
		expect(rows["Taxes and Charges"]).toBe("Hidden");
		expect(rows["Total Amount"]).not.toBe("Hidden");
		sheet.unmount();
	});

	it("keeps a figure visible when only another document type is masked (F32) and hides the open set it places (F19)", () => {
		const posting = calendar("F32");
		expect(posting.access.payable.hidden).toEqual({ posting_basis: ["Journal Entry"] });
		expect(canOpenList({ kind: "day", side: "payable" }, posting)).toBe(true);
		expect(format.money(posting.days[4].payable?.grand)).not.toBe("Hidden");

		const overview = calendar("F19");
		expect(overview.cards.payable.total).toBeNull();
		expect(format.money(overview.cards.payable.total)).toBe("Hidden");
		expect(format.money(overview.cards.receivable.total)).not.toBe("Hidden");
		expect(openReason(overview.access, "payable")).toBe(
			"You do not have permission to view Posting Date"
		);
		expect(canOpenList({ kind: "adjustments", side: "payable" }, overview)).toBe(true);
	});

	it("hides every payable day figure of the due view when a Journal Entry posting date is masked (F33)", () => {
		const book = calendar("F33");
		const day = book.days[4];
		expect(openFigure(day.payable, book, "payable", format).text).toBe("Hidden");
		expect(openFigure(day.receivable, book, "receivable", format).text).not.toBe("Hidden");
		expect(dayAriaLabel(day.date, day, book, "grand", format)).toContain("Pay Hidden");
		const wrapper = grid(book);
		expect(wrapper.get('.pcal2-day[data-date="2026-12-05"]').text()).toContain("Hidden");
		wrapper.unmount();
	});
});

describe("empty month and empty day", () => {
	it("shows the empty text only when is_empty is true", () => {
		expect(emptyMonth({ is_empty: true })).toBe(true);
		expect(emptyMonth({ is_empty: false })).toBe(false);
		expect(emptyMonth({ is_empty: null })).toBe(false);
		expect(emptyMonth(undefined)).toBe(false);
	});

	it("does not say 'No invoices in this month.' when is_empty is null (masked) or false", () => {
		const masked = grid(calendar("F27"));
		expect(calendar("F27").is_empty).toBeNull();
		expect(masked.text()).not.toContain("No invoices in this month.");
		masked.unmount();
		const forbidden = grid(calendar("F26"));
		expect(calendar("F26").is_empty).toBe(false);
		expect(forbidden.text()).not.toContain("No invoices in this month.");
		forbidden.unmount();
	});

	it("shows it for a user who sees one side when that side has no invoices (E-m)", () => {
		const book = calendar("F30");
		book.access = calendar("F26").access;
		book.is_empty = true;
		for (const day of book.days) day.receivable = null;
		const wrapper = grid(book);
		expect(wrapper.get(".pcal2-legend strong").text()).toBe("No invoices in this month.");
		wrapper.unmount();
		const list = grid(book, { display: "list" });
		expect(list.get(".pcal2-empty").text()).toBe("No invoices in this month.");
		// It sits outside the horizontal scroll area, so a narrow screen cannot cut it.
		expect(list.find(".pcal2-table-wrap .pcal2-empty").exists()).toBe(false);
		expect(list.find(".pcal2-table-wrap").exists()).toBe(false);
		list.unmount();
	});

	it("fails closed: a side that is allowed but has no count reads Hidden, not No invoices", () => {
		const book = calendar("F30");
		book.is_empty = null;
		book.month.payable.count = null;
		const list = grid(book, { display: "list" });
		expect(list.get(".pcal2-empty").text()).toBe("Hidden");
		list.unmount();
		const known = grid(calendar("F30"), { display: "list" });
		expect(known.get(".pcal2-empty").text()).toBe("No invoices in this month.");
		known.unmount();
		const quiet = calendar("F30");
		quiet.is_empty = false;
		const none = grid(quiet, { display: "list" });
		expect(none.get(".pcal2-empty").text()).toBe("No invoices.");
		none.unmount();
	});

	it("renders the rows of a month with invoices in the List display and no empty text", () => {
		const book = calendar("F20");
		const wrapper = grid(book, { display: "list" });
		const withInvoices = book.days.filter(
			(day) => day.payable.count > 0 || day.receivable.count > 0
		);
		expect(withInvoices.length).toBeGreaterThan(0);
		expect(wrapper.findAll(".pcal2-tbl tbody .pcal2-linkbtn")).toHaveLength(
			withInvoices.length
		);
		expect(wrapper.find(".pcal2-empty").exists()).toBe(false);
		expect(wrapper.find(".pcal2-legend strong").exists()).toBe(false);
		wrapper.unmount();
	});

	it("shows the empty text for an empty month on both sides", () => {
		const wrapper = grid(calendar("F30"));
		expect(calendar("F30").is_empty).toBe(true);
		expect(wrapper.get(".pcal2-legend strong").text()).toBe("No invoices in this month.");
		wrapper.unmount();
	});

	it("leaves a forbidden side out of the empty-day rule and never counts a null as none", () => {
		const book = calendar("F26");
		const noPayable = book.days.find((day) => day.payable.count === 0);
		expect(noPayable.receivable).toBeNull();
		expect(emptyDay(noPayable, book.access)).toBe(true);
		expect(emptyDay(noPayable, undefined)).toBe(false);
		expect(dayAriaLabel(noPayable.date, noPayable, book, "grand", format)).toMatch(
			/No invoices\.$/
		);
		const masked = calendar("F33");
		expect(emptyDay(masked.days[0], masked.access)).toBe(false);
	});

	it("does not call a day empty when both sides are forbidden (there is nothing to count)", () => {
		const access = { payable: { status: "forbidden" }, receivable: { status: "forbidden" } };
		const day = { payable: null, receivable: null };
		expect(emptyDay(day, access)).toBe(false);
	});
});
