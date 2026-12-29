import { flushPromises, mount } from "@vue/test-utils";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import * as api from "@/api/paymentCalendarV2";
import { expandFixture } from "@/api/paymentCalendarV2Stub";
import CalendarGrid from "./CalendarGrid.vue";
import { paymentFormatter } from "./format";

const format = paymentFormatter(expandFixture("F02").data.formats, "INR");
const popup = () => document.querySelector(".pcal2-preview");
const list = (overrides) => ({ ok: true, data: { ...expandFixture("F40").data, ...overrides } });
let book;
let busy;
let wrapper;

const cell = (date) => wrapper.get(`button[data-date="${date}"]`);

async function hover(date, pointerType = "mouse") {
	await cell(date).trigger("pointerenter", { pointerType });
	vi.advanceTimersByTime(300);
	await flushPromises();
}

beforeEach(() => {
	vi.useFakeTimers();
	book = expandFixture("F26").data;
	busy = book.days.find((day) => day.payable?.count > 0).date;
	wrapper = mount(CalendarGrid, {
		attachTo: document.body,
		props: {
			book,
			books: [book],
			selected: busy,
			today: busy,
			ym: busy.slice(0, 7),
			week: [],
			display: "month",
			basis: "grand",
			format,
			firstWeekday: "Monday",
		},
	});
});

afterEach(() => {
	wrapper.unmount();
	vi.useRealTimers();
	vi.restoreAllMocks();
});

describe("day hover popup", () => {
	it("shows the party, invoice and amounts of the hovered day only", async () => {
		const getList = vi.spyOn(api, "getList").mockResolvedValue(list());
		await hover(busy);
		const row = list().data.rows[0];
		expect(popup().textContent).toContain(row.party_name);
		expect(popup().textContent).toContain(row.voucher_no);
		expect(popup().textContent).toContain(format.money(row.company.total));
		for (const [args] of getList.mock.calls)
			expect(args).toMatchObject({ kind: "day", date: busy, view: book.view, page_size: 5 });
	});

	it("asks for the hovered day when another day is selected", async () => {
		const getList = vi.spyOn(api, "getList").mockResolvedValue(list());
		const other = book.days.find((day) => day.date !== busy && day.payable?.count > 0).date;
		await hover(other);
		expect(getList).toHaveBeenCalled();
		for (const [args] of getList.mock.calls) expect(args.date).toBe(other);
	});

	it("reads each day once, and again after a failed read", async () => {
		const getList = vi.spyOn(api, "getList").mockResolvedValue({ ok: false });
		await hover(busy);
		const reads = getList.mock.calls.length;
		expect(popup().textContent).toContain("Select the day to see its invoices.");
		getList.mockResolvedValue(list());
		await hover(busy);
		expect(getList).toHaveBeenCalledTimes(reads * 2);
		await hover(busy);
		expect(getList).toHaveBeenCalledTimes(reads * 2);
	});

	it("says how many invoices are left out", async () => {
		const { rows } = list().data;
		vi.spyOn(api, "getList").mockResolvedValue(list({ rows: rows.slice(0, 1), total: 9 }));
		await hover(busy);
		expect(popup().textContent).toContain("+8 more.");
	});

	it("hides a masked party", async () => {
		const [row] = list().data.rows;
		vi.spyOn(api, "getList").mockResolvedValue(
			list({ rows: [{ ...row, party: null, party_name: null }], total: 1 })
		);
		await hover(busy);
		expect(popup().querySelector(".pcal2-preview-party").textContent).toBe("Hidden");
	});

	it("stays while the pointer is on it, and closes on leave, Escape and click", async () => {
		vi.spyOn(api, "getList").mockResolvedValue(list());
		await hover(busy);
		await cell(busy).trigger("pointerleave");
		popup().dispatchEvent(new Event("pointerenter"));
		vi.advanceTimersByTime(500);
		await flushPromises();
		expect(popup()).not.toBeNull();
		popup().dispatchEvent(new Event("pointerleave"));
		vi.advanceTimersByTime(150);
		await flushPromises();
		expect(popup()).toBeNull();

		await hover(busy);
		window.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape" }));
		await flushPromises();
		expect(popup()).toBeNull();

		await hover(busy);
		await cell(busy).trigger("click");
		expect(popup()).toBeNull();
		expect(wrapper.emitted("select")).toHaveLength(1);
	});

	it("does not open for touch, a quick pass, or a day with no invoices", async () => {
		const getList = vi.spyOn(api, "getList").mockResolvedValue(list());
		await hover(busy, "touch");
		await cell(busy).trigger("pointerenter", { pointerType: "mouse" });
		vi.advanceTimersByTime(200);
		await cell(busy).trigger("pointerleave");
		vi.advanceTimersByTime(500);
		const empty = book.days.find((day) => !day.payable?.count && !day.receivable?.count);
		if (empty) await hover(empty.date);
		await flushPromises();
		expect(popup()).toBeNull();
		expect(getList).not.toHaveBeenCalled();
	});
});
