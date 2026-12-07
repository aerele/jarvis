import { defineComponent } from "vue";
import { mount, flushPromises } from "@vue/test-utils";
import { createMemoryHistory, createRouter } from "vue-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import * as api from "@/api/paymentCalendarV2";
import { report } from "@/lib/errorReporter";
import { expandFixture } from "@/api/paymentCalendarV2Stub";
import { usePaymentCalendarV2 } from "./usePaymentCalendarV2";

vi.mock("@/lib/errorReporter", () => ({ report: vi.fn() }));
vi.mock("@/api/paymentCalendarV2", async (load) => ({
	...(await load()),
	listCompanies: vi.fn(),
	getContext: vi.fn(),
	getPreferences: vi.fn(),
	setPreferences: vi.fn(),
	getOverview: vi.fn(),
	getCalendar: vi.fn(),
}));

let wrapper;
let calendar;
let router;
const company = "Aerele Demo Pvt Ltd";

beforeEach(() => {
	vi.resetAllMocks();
	api.listCompanies.mockResolvedValue(expandFixture("F01"));
	api.getPreferences.mockResolvedValue(expandFixture("F06"));
	api.getContext.mockResolvedValue(expandFixture("F02"));
	api.getOverview.mockResolvedValue(expandFixture("F10"));
	api.getCalendar.mockResolvedValue(expandFixture("F30"));
	api.setPreferences.mockResolvedValue(expandFixture("F08"));
});

afterEach(() => {
	wrapper?.unmount();
	vi.useRealTimers();
	vi.restoreAllMocks();
});

async function start(query = "") {
	const Root = defineComponent({
		setup() {
			calendar = usePaymentCalendarV2();
			return () => null;
		},
	});
	router = createRouter({
		history: createMemoryHistory(),
		routes: [{ path: "/", component: Root }],
	});
	await router.push("/" + query);
	wrapper = mount(Root, { global: { plugins: [router] } });
	await flushPromises();
	return calendar;
}

describe("Payment Calendar v2 state", () => {
	it("selects the bookmarked day and keeps a later manual selection", async () => {
		await start("?ym=2026-11&day=2026-11-18");
		expect(calendar.model.selectedDate).toBe("2026-11-18");
		calendar.selectDate("2026-11-19");
		await flushPromises();
		calendar.setFilter("amountBasis", "net");
		await flushPromises();
		expect(calendar.model.selectedDate).toBe("2026-11-19");
	});

	it.each(["2026-11-31", "2026-12-18", "2026-11-18&day=2026-11-19"])(
		"ignores a day outside the displayed month or an invalid day (%s)",
		async (day) => {
			await start(`?ym=2026-11&day=${day}`);
			expect(calendar.model.selectedDate).toBe("2026-11-01");
		}
	);

	it("reads both months of a crossing week, then changes display filters without reading figures", async () => {
		await start("?display=week&ym=2026-11&view=posting");
		expect(api.getOverview.mock.calls).toEqual([[{ company, refresh: 1 }]]);
		calendar.selectDate("2026-11-30");
		await flushPromises();
		expect(api.getCalendar.mock.calls.slice(-2)).toEqual([
			[{ company, view: "posting", ym: "2026-11" }],
			[{ company, view: "posting", ym: "2026-12" }],
		]);
		api.getCalendar.mockClear();
		calendar.setFilter("amountBasis", "net");
		await flushPromises();
		calendar.setFilter("currency", "party");
		await flushPromises();
		expect(api.getCalendar).not.toHaveBeenCalled();
		expect(api.getOverview).toHaveBeenCalledTimes(1);
		expect(router.currentRoute.value.query).toMatchObject({
			amount_basis: "net",
			currency: "party",
		});
		expect(api.setPreferences.mock.lastCall[0]).toEqual({
			company,
			view: "posting",
			amount_basis: "net",
			currency: "party",
		});
	});

	it("polls overview with refresh zero and rereads the calendar when preparation ends", async () => {
		vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout", "Date"] });
		vi.spyOn(document, "hidden", "get").mockReturnValue(false);
		api.getOverview.mockResolvedValueOnce(expandFixture("F11"));
		api.getCalendar.mockResolvedValueOnce(expandFixture("F25"));
		await start();
		expect(calendar.currentMonth.value.open_state).toBe("preparing");
		await vi.advanceTimersByTimeAsync(expandFixture("F11").data.job.retry_after_ms);
		expect(api.getOverview.mock.calls).toEqual([
			[{ company, refresh: 1 }],
			[{ company, refresh: 0 }],
		]);
		expect(api.getCalendar).toHaveBeenCalledTimes(2);
		expect(calendar.currentMonth.value.open_state).toBe("ready");
	});

	it("drops an old view's data after a change", async () => {
		let resolve;
		api.getCalendar.mockImplementationOnce(
			() =>
				new Promise((done) => {
					resolve = done;
				})
		);
		api.getCalendar.mockResolvedValueOnce(expandFixture("F21"));
		await start();
		calendar.setFilter("view", "posting");
		await flushPromises();
		resolve(expandFixture("F20"));
		await flushPromises();
		expect(calendar.currentMonth.value.view).toBe("posting");
	});
	it.each([
		["F60", "invalid_request", false],
		["F61", "forbidden", false],
		["F62", "temporarily_unavailable", true],
		["F64", "rate_limited", true],
		["F65", "page_updated", false],
		["F66", "internal_error", true],
	])(
		"keeps the code and the retryable flag of the %s envelope (section 8)",
		async (id, code, retryable) => {
			api.getOverview.mockResolvedValue(expandFixture(id));
			await start();
			expect(calendar.error.value).toEqual({
				code,
				state: expandFixture(id).state,
				retryable,
			});
		}
	);
});

const network = { ok: false, code: "network_error", state: "failed", retryable: true };
const fakeClock = () => {
	vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout", "Date"] });
	vi.spyOn(document, "hidden", "get").mockReturnValue(false);
};

describe("Payment Calendar v2 state: a refresh that fails with figures on the screen", () => {
	it("keeps the overview and the days, flags the stale data and clears it when a read works", async () => {
		fakeClock();
		vi.setSystemTime(new Date("2026-12-05T10:00:00+05:30"));
		api.getOverview.mockResolvedValueOnce(expandFixture("F14"));
		await start();
		expect(calendar.model.overview.state).toBe("refreshing");
		api.getOverview.mockResolvedValueOnce(network);
		await vi.advanceTimersByTimeAsync(15000);
		expect(calendar.model.overview.state).toBe("refreshing");
		expect(calendar.error.value).toBeFalsy();
		expect(calendar.refreshFailed.value).toBe(true);
		expect(calendar.currentMonth.value).toBeTruthy();
		api.getOverview.mockResolvedValueOnce(expandFixture("F10"));
		await vi.advanceTimersByTimeAsync(15000);
		expect(calendar.refreshFailed.value).toBe(false);
		expect(calendar.model.overview.state).toBe("ready");
	});

	it("retries 15, 30 and 60 s after each failure, then stops", async () => {
		fakeClock();
		// Keep the site's midnight refresh outside the retry window.
		vi.setSystemTime(new Date("2026-12-05T10:00:00+05:30"));
		api.getOverview.mockResolvedValueOnce(expandFixture("F14"));
		await start();
		api.getOverview.mockResolvedValue(network);
		await vi.advanceTimersByTimeAsync(15000);
		const calls = () => api.getOverview.mock.calls.length;
		const afterFirst = calls();
		await vi.advanceTimersByTimeAsync(14999);
		expect(calls()).toBe(afterFirst);
		await vi.advanceTimersByTimeAsync(1);
		expect(calls()).toBe(afterFirst + 1);
		await vi.advanceTimersByTimeAsync(30000);
		expect(calls()).toBe(afterFirst + 2);
		await vi.advanceTimersByTimeAsync(60000);
		expect(calls()).toBe(afterFirst + 3);
		await vi.advanceTimersByTimeAsync(10 * 60000);
		expect(calls()).toBe(afterFirst + 3);
		expect(calendar.model.overview).toBeTruthy();
		expect(calendar.error.value).toBeFalsy();
	});

	it("shows the error when there is no overview to keep", async () => {
		api.getOverview.mockResolvedValue(network);
		await start();
		expect(calendar.error.value).toMatchObject({ code: "network_error" });
		expect(calendar.refreshFailed.value).toBe(false);
	});

	it("keeps a month's days when a refresh of that month fails", async () => {
		fakeClock();
		api.getCalendar.mockResolvedValueOnce(expandFixture("F20"));
		await start();
		const days = calendar.currentMonth.value.days;
		api.getCalendar.mockResolvedValue(network);
		await vi.advanceTimersByTimeAsync(15000);
		expect(calendar.currentMonth.value.days).toBe(days);
		expect(calendar.refreshFailed.value).toBe(true);
		expect(calendar.error.value).toBeFalsy();
	});
});

describe("Payment Calendar v2 state: when the figures are read again", () => {
	it("reads the months again when the stamp of a refreshing overview moves on", async () => {
		fakeClock();
		api.getOverview.mockResolvedValueOnce(expandFixture("F14"));
		await start();
		const reads = api.getCalendar.mock.calls.length;
		const newer = expandFixture("F14");
		newer.data.as_of = { at: "2026-12-05T12:55:00", is_today: true };
		api.getOverview.mockResolvedValueOnce(newer);
		await vi.advanceTimersByTimeAsync(15000);
		expect(api.getCalendar.mock.calls.length).toBe(reads + 1);
	});

	it("reads the months again when the overview leaves refreshing with the same stamp", async () => {
		fakeClock();
		api.getOverview.mockResolvedValueOnce(expandFixture("F14"));
		await start();
		const reads = api.getCalendar.mock.calls.length;
		const done = expandFixture("F10");
		done.data.as_of = expandFixture("F14").data.as_of;
		api.getOverview.mockResolvedValueOnce(done);
		await vi.advanceTimersByTimeAsync(15000);
		expect(api.getCalendar.mock.calls.length).toBe(reads + 1);
	});

	it("reads the months again when the overview leaves refreshing", async () => {
		fakeClock();
		api.getOverview.mockResolvedValueOnce(expandFixture("F14"));
		await start();
		const reads = api.getCalendar.mock.calls.length;
		api.getOverview.mockResolvedValueOnce(expandFixture("F10"));
		await vi.advanceTimersByTimeAsync(15000);
		expect(api.getCalendar.mock.calls.length).toBeGreaterThan(reads);
	});

	it("reads the months again when the stamp of a ready overview changes, and not when it stays", async () => {
		fakeClock();
		await start();
		const reads = api.getCalendar.mock.calls.length;
		const newer = expandFixture("F10");
		newer.data.as_of = { at: "2026-12-05T13:30:00", is_today: true };
		api.getOverview.mockResolvedValue(newer);
		calendar.refresh();
		await flushPromises();
		expect(api.getCalendar.mock.calls.length).toBeGreaterThan(reads);
		const after = api.getCalendar.mock.calls.length;
		calendar.refresh();
		await flushPromises();
		// The refresh itself starts one read of the month. The unchanged stamp adds no second one.
		expect(api.getCalendar.mock.calls.length).toBe(after + 1);
	});

	it("reads a book again once when it is preparing next to a ready overview", async () => {
		fakeClock();
		api.getCalendar.mockResolvedValueOnce(expandFixture("F25"));
		await start();
		expect(api.getCalendar).toHaveBeenCalledTimes(2);
		expect(calendar.currentMonth.value.open_state).toBe("ready");
	});

	it("does not read again forever when the book stays preparing", async () => {
		fakeClock();
		api.getCalendar.mockResolvedValue(expandFixture("F25"));
		await start();
		await vi.advanceTimersByTimeAsync(60000);
		expect(api.getCalendar.mock.calls.length).toBeLessThanOrEqual(3);
	});
});

describe("Payment Calendar v2 state: midnight", () => {
	it("reads the overview and the months at the next midnight of the site, and again the day after", async () => {
		fakeClock();
		vi.setSystemTime(new Date("2026-12-05T23:59:00+05:30"));
		await start();
		const overview = api.getOverview.mock.calls.length;
		const months = api.getCalendar.mock.calls.length;
		await vi.advanceTimersByTimeAsync(59000);
		expect(api.getOverview.mock.calls.length).toBe(overview);
		await vi.advanceTimersByTimeAsync(2000);
		expect(api.getOverview.mock.calls.length).toBe(overview + 1);
		expect(api.getCalendar.mock.calls.length).toBe(months + 1);
		const next = api.getOverview.mock.calls.length;
		await vi.advanceTimersByTimeAsync(24 * 3600 * 1000);
		expect(api.getOverview.mock.calls.length).toBe(next + 1);
	});

	it("sets no midnight timer when the time zone is not valid", async () => {
		fakeClock();
		const context = expandFixture("F02");
		context.data.formats.date.time_zone = "Not/AZone";
		api.getContext.mockResolvedValue(context);
		await start();
		expect(vi.getTimerCount()).toBe(0);
	});
});

describe("Payment Calendar v2 state: companies", () => {
	const page = (names, next_cursor) => ({
		ok: true,
		data: { rows: names.map((name) => ({ name, currency: "INR" })), next_cursor },
	});

	it("adds the next page without a duplicate, and restarts the list on cursor_stale", async () => {
		api.listCompanies.mockResolvedValueOnce(page(["A", "B"], "c1"));
		api.getPreferences.mockResolvedValue({ ok: false, code: "internal_error" });
		await start();
		api.listCompanies.mockResolvedValueOnce(page(["B", "C"], null));
		await calendar.moreCompanies();
		expect(calendar.model.companies.map((row) => row.name)).toEqual(["A", "B", "C"]);
		expect(calendar.model.companyCursor).toBe(null);
		calendar.model.companyCursor = "old";
		const overview = api.getOverview.mock.calls.length;
		api.listCompanies
			.mockResolvedValueOnce(expandFixture("F63"))
			.mockResolvedValueOnce(page(["A", "B"], "c9"));
		await calendar.moreCompanies();
		expect(api.listCompanies.mock.lastCall[0]).toEqual({ txt: "" });
		expect(calendar.model.companies.map((row) => row.name)).toEqual(["A", "B"]);
		expect(calendar.model.companyCursor).toBe("c9");
		expect(api.getOverview.mock.calls.length).toBe(overview);
		expect(calendar.model.error).toBe(null);
	});

	it("shows an inline error when more companies cannot be read, and keeps the ones it has", async () => {
		api.listCompanies.mockResolvedValueOnce(page([company, "B"], "c1"));
		await start();
		api.listCompanies.mockResolvedValueOnce(network);
		await calendar.moreCompanies();
		expect(calendar.model.companiesError).toBe(true);
		expect(calendar.model.companies).toHaveLength(2);
		expect(calendar.model.error).toBe(null);
	});

	it("searches by text, keeps the chosen company in the options and ignores an old answer", async () => {
		await start();
		let late;
		api.listCompanies.mockImplementationOnce(
			() =>
				new Promise((done) => {
					late = done;
				})
		);
		const slow = calendar.searchCompanies("zz");
		api.listCompanies.mockResolvedValueOnce(page(["Big Manufacturing Ltd"], null));
		await calendar.searchCompanies("big");
		late(page(["Wrong"], null));
		await slow;
		expect(calendar.model.companies.map((row) => row.name)).toEqual(["Big Manufacturing Ltd"]);
		expect(calendar.companyOptions.value.map((row) => row.name)).toEqual([
			company,
			"Big Manufacturing Ltd",
		]);
	});

	it("drops the answer of an earlier company choice (race)", async () => {
		await start();
		let late;
		api.getContext.mockImplementationOnce(
			() =>
				new Promise((done) => {
					late = done;
				})
		);
		const first = calendar.chooseCompany("Aerele Exports LLC");
		api.getContext.mockResolvedValueOnce({
			...expandFixture("F02"),
			data: {
				...expandFixture("F02").data,
				company: { name: "Big Manufacturing Ltd", currency: "INR" },
			},
		});
		await calendar.chooseCompany("Big Manufacturing Ltd");
		late(expandFixture("F02"));
		await first;
		await flushPromises();
		expect(calendar.model.company).toBe("Big Manufacturing Ltd");
		expect(calendar.model.context.company.name).toBe("Big Manufacturing Ltd");
		expect(api.getOverview.mock.lastCall[0].company).toBe("Big Manufacturing Ltd");
	});
});

describe("Payment Calendar v2 state: saving the selection", () => {
	it("does not save on the first load", async () => {
		await start();
		expect(api.setPreferences).not.toHaveBeenCalled();
	});

	it("saves one request at a time and then the latest selection only", async () => {
		await start();
		let finish;
		api.setPreferences.mockImplementationOnce(
			() =>
				new Promise((done) => {
					finish = done;
				})
		);
		calendar.setFilter("amountBasis", "net");
		calendar.setFilter("currency", "party");
		calendar.setFilter("view", "posting");
		expect(api.setPreferences).toHaveBeenCalledTimes(1);
		finish(expandFixture("F08"));
		await flushPromises();
		expect(api.setPreferences).toHaveBeenCalledTimes(2);
		expect(api.setPreferences.mock.lastCall[0]).toEqual({
			company,
			view: "posting",
			amount_basis: "net",
			currency: "party",
		});
	});

	it("flags a save that failed", async () => {
		await start();
		api.setPreferences.mockResolvedValue(network);
		calendar.setFilter("amountBasis", "net");
		await flushPromises();
		expect(calendar.model.preferenceError).toBe(true);
	});
});

describe("Payment Calendar v2 state: moving between dates", () => {
	it("stops at the edge of the allowed months, in month view and in week view", async () => {
		const context = expandFixture("F02");
		context.data.nav = { min_ym: "2026-12", max_ym: "2026-12" };
		api.getContext.mockResolvedValue(context);
		await start();
		expect(calendar.canMove(-1)).toBe(false);
		expect(calendar.canMove(1)).toBe(false);
		calendar.selectDate("2027-01-04");
		expect(calendar.model.selectedDate).toBe("2026-12-05");
	});

	it("moves a week at a time and blocks a week that would leave the range", async () => {
		const context = expandFixture("F02");
		context.data.nav = { min_ym: "2026-12", max_ym: "2027-01" };
		api.getContext.mockResolvedValue(context);
		await start("?display=week");
		expect(calendar.canMove(1)).toBe(true);
		calendar.move(1);
		expect(calendar.model.selectedDate).toBe("2026-12-12");
		calendar.selectDate("2027-01-26");
		expect(calendar.canMove(1)).toBe(false);
		calendar.selectDate("2026-12-02");
		// The week of 30 Nov to 6 Dec starts before the first allowed month.
		expect(calendar.canMove(-1)).toBe(false);
	});
});

describe("Payment Calendar v2 state: errors are reported once", () => {
	it("reports a client-only failure of a read", async () => {
		api.getOverview.mockRejectedValue(new TypeError("boom"));
		await start();
		expect(report).toHaveBeenCalledWith(
			expect.objectContaining({ error_class: "PaymentCalendarRead" })
		);
	});
});
