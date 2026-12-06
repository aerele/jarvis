import { mount } from "@vue/test-utils";
import { describe, expect, it } from "vitest";
import { expandFixture } from "@/api/paymentCalendarV2Stub";
import CalendarDetails from "./CalendarDetails.vue";
import CalendarGrid from "./CalendarGrid.vue";
import { dayAriaLabel } from "./dayAriaLabel";
import { paymentFormatter } from "./format";
import { canOpenList, emptyDay, emptyMonth, masked, openFigure, openReason } from "./figures";

const formats = expandFixture("F02").data.formats;
const format = paymentFormatter(formats, "INR");
const calendar = (id) => expandFixture(id).data;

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

	it("keeps the week figures in a keyed set, so a missing side cannot shift the rows", () => {
		const book = calendar("F26");
		const wrapper = grid(book, {
			display: "week",
			week: book.days.slice(0, 7).map((day) => day.date),
			selected: book.days[1].date,
		});
		const labels = [...wrapper.findAll(".pcal2-wday")[1].findAll(".pcal2-week-label")].map(
			(node) => node.text()
		);
		expect(labels).toEqual(["Purchase Grand Total", "Outstanding Amount"]);
		wrapper.unmount();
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
