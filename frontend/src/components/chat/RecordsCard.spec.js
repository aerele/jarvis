import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
vi.mock("frappe-ui", async () => await import("@/test/frappeUiStubs.js"));
vi.mock("@/api", () => ({
	rowsState: vi.fn(),
	rowsPreview: vi.fn(),
	confirmRows: vi.fn(),
	markRows: vi.fn(),
	finishRows: vi.fn(),
	startRows: vi.fn(),
	stopRows: vi.fn(),
}));
import { flushPromises, mount } from "@vue/test-utils";
import * as api from "@/api";
import RecordsCard from "./RecordsCard.vue";
import { taskCard } from "../../lib/recordsCardFixture.js";

const state = (rows = {}) => ({ ok: true, data: { rows, counts: {} } });
const mountCard = async (n = 47, rows = {}, props = {}) => {
	api.rowsState.mockResolvedValue(state(rows));
	const w = mount(RecordsCard, {
		props: { card: taskCard(n), token: "tok", conversation: "c1", ...props },
	});
	await flushPromises();
	return w;
};

beforeEach(() => vi.resetAllMocks());

describe("RecordsCard", () => {
	// Break: B1 words or the one total; "batch" wording reappearing.
	it("review: one list, one total, the button follows the ticks", async () => {
		const w = await mountCard();
		expect(w.find("[data-records-title]").text()).toBe("Create 47 Tasks");
		expect(w.find("[data-records-status]").text()).toBe("47 of 47 selected");
		expect(w.find("[data-records-primary]").text()).toBe("Create 47 Tasks");
		expect(w.find("[data-records-hint]").text()).toBe("Scroll for all 47");
		expect(w.findAll("[data-row]")).toHaveLength(47);
		expect(w.text()).not.toMatch(/batch|group|page \d/i);
		await w.find('[data-row="0"] input[type=checkbox]').setValue(false);
		await w.find('[data-row="1"] input[type=checkbox]').setValue(false);
		expect(w.find("[data-records-primary]").text()).toBe("Create 45 Tasks");
		expect(w.find("[data-records-title]").text()).toBe("Create 47 Tasks");
	});

	// Break: the app's own input reset paints over the frappe-ui field (black border, the
	// icon on the text), or a one-record card asks to "Search 1 Tasks".
	it("the search field opts out of the app input reset, and one record has none", async () => {
		const field = (await mountCard(4)).find(".rc-search");
		expect(field.classes()).toContain("jv-fui");
		expect((await mountCard(1)).find(".rc-search").exists()).toBe(false);
	});

	// Break: Create leaves unticked rows waiting, or makes rows with a model call between them.
	it("Create leaves the unticked rows out, then makes each row on its own call, in order", async () => {
		const w = await mountCard(4);
		await w.find('[data-row="3"] input[type=checkbox]').setValue(false);
		const calls = [];
		api.markRows.mockImplementation(async (t, c, rows, to) => {
			calls.push(["mark", rows, to]);
			return state({ 3: { s: "removed" } });
		});
		let made = {};
		api.confirmRows.mockImplementation(async (t, c, rows) => {
			calls.push(["rows", rows]);
			made = {
				...made,
				[rows[0]]: { s: "created", doctype: "Task", name: `TASK-${rows[0]}` },
			};
			return state({ 3: { s: "removed" }, ...made });
		});
		await w.find("[data-records-primary]").trigger("click");
		await flushPromises();
		expect(calls).toEqual([
			["mark", [3], "removed"],
			["rows", [0]],
			["rows", [1]],
			["rows", [2]],
		]);
		expect(w.find('[data-row="0"]').text()).toContain("TASK-0");
	});

	// Break: the run does not hand the ended card to the host, so no receipt or continuation.
	it("emits ended with the reply of the call that ended the card", async () => {
		const w = await mountCard(2);
		const done = {
			ok: true,
			pa_status: "Executed",
			data: { rows: {}, counts: {}, created: [] },
		};
		api.confirmRows.mockResolvedValueOnce(
			state({ 0: { s: "created", name: "TASK-0", doctype: "Task" } })
		);
		api.confirmRows.mockResolvedValueOnce(done);
		await w.find("[data-records-primary]").trigger("click");
		await flushPromises();
		expect(w.emitted("ended")).toEqual([[done]]);
	});

	// Break: B4 spinner and Stop; Stop must leave the rest waiting.
	it("creating shows the count, Creating n of m and Stop; Stop ends after the row in flight", async () => {
		const w = await mountCard(3);
		let release;
		api.confirmRows.mockImplementationOnce(
			() =>
				new Promise(
					(r) =>
						(release = () =>
							r(state({ 0: { s: "created", name: "TASK-0", doctype: "Task" } })))
				)
		);
		await w.find("[data-records-primary]").trigger("click");
		await flushPromises();
		expect(w.find("[data-records-title]").text()).toBe("Creating 3 Tasks");
		expect(w.find("[data-records-primary]").text()).toBe("Creating 1 of 3");
		expect(w.find('[data-row="0"] .rc-spin').exists()).toBe(true);
		await w.find("[data-records-stop]").trigger("click");
		release();
		await flushPromises();
		expect(api.confirmRows).toHaveBeenCalledTimes(1);
		expect(w.find("[data-records-title]").text()).toBe("1 of 3 Tasks created");
		expect(w.find("[data-records-primary]").text()).toBe("Create 2 more");
	});

	// Break: B5, some failed: reasons on top, Retry 2 and Leave them, created rows folded.
	it("some failed: failed rows on top with their reason, Retry 2, Leave them", async () => {
		const rows = {};
		for (let i = 0; i < 5; i++) rows[i] = { s: "created", doctype: "Task", name: `TASK-${i}` };
		rows[1] = { s: "failed", error: "Project Agents is closed." };
		rows[3] = { s: "failed", error: "You can not create Tasks in Project Jarvis Chat." };
		const w = await mountCard(5, rows);
		expect(w.find("[data-records-title]").text()).toBe("Created 3 of 5 Tasks");
		expect(w.find("[data-records-badge]").text()).toBe("2 failed");
		expect(w.findAll("[data-row]")).toHaveLength(2);
		expect(w.findAll("[data-row-error]").map((e) => e.text())).toEqual([
			"Project Agents is closed.",
			"You can not create Tasks in Project Jarvis Chat.",
		]);
		expect(w.find("[data-records-primary]").text()).toBe("Retry 2");
		await w.find("[data-records-fold]").trigger("click");
		expect(w.findAll("[data-row]")).toHaveLength(5);
		api.finishRows.mockResolvedValue({
			ok: true,
			pa_status: "Executed",
			data: { rows, counts: {} },
		});
		await w.find("[data-records-leave]").trigger("click");
		await flushPromises();
		expect(api.finishRows).toHaveBeenCalledWith("tok", "c1");
		expect(w.emitted("ended")).toHaveLength(1);
	});

	// Break: Remove / Undo are not wired to the row state.
	it("Remove leaves a row out and Undo takes it back", async () => {
		const w = await mountCard(3);
		api.markRows.mockResolvedValueOnce(state({ 1: { s: "removed" } }));
		const remove = w
			.findAll('[data-row="1"] .fui-menuitem')
			.find((b) => b.text() === "Remove");
		await remove.trigger("click");
		await flushPromises();
		expect(api.markRows).toHaveBeenCalledWith("tok", "c1", [1], "removed");
		expect(w.find('[data-row="1"]').attributes("data-row-state")).toBe("removed");
		api.markRows.mockResolvedValueOnce(state({}));
		await w.find("[data-row-undo]").trigger("click");
		await flushPromises();
		expect(w.find('[data-row="1"]').attributes("data-row-state")).toBe("waiting");
	});

	// Break: Cancel with nothing made must discard like any card; with rows made it ends the card.
	it("Cancel discards a card with nothing made", async () => {
		const w = await mountCard(3);
		await w.find("[data-records-cancel]").trigger("click");
		expect(w.emitted("discard")).toHaveLength(1);
		expect(api.finishRows).not.toHaveBeenCalled();
	});

	// Break: a click on a row does not show its fields in place.
	it("a row opens in place to show its fields and Create this one", async () => {
		const w = await mountCard(3);
		await w.find('[data-row="1"] .rc-subject').trigger("click");
		expect(w.find("[data-row-detail]").text()).toContain("Description");
		expect(w.find("[data-row-detail]").text()).toContain("Create this one");
	});

	// Break: a card left disabled while the reply streams could still create rows.
	it("creates nothing while the parent turn is streaming", async () => {
		const w = await mountCard(3, {}, { disabled: true });
		expect(w.find("[data-records-primary]").attributes("disabled")).toBeDefined();
	});

	// Break: the card parks with a money cap or app taint warning and the person never sees it.
	it("shows the risk line and the warning above the list", async () => {
		const card = taskCard(3);
		card.warning = {
			money_cap: "Above the money cap of 1,000.00: 9,000.00. Review it, then approve.",
			app_taint: "This came after reading GitHub. Check the values.",
		};
		card.risk = "sensitive";
		card.risk_line = "This changes how every user logs in.";
		api.rowsState.mockResolvedValue(state());
		const w = mount(RecordsCard, { props: { card, token: "tok", conversation: "c1" } });
		await flushPromises();
		expect(w.find("[data-records-banner]").text()).toBe(
			"This changes how every user logs in."
		);
		const warn = w.find("[data-records-warning]").text();
		expect(warn).toContain("Above the money cap of 1,000.00");
		expect(warn).toContain("This came after reading GitHub.");
		// above the list and the buttons, in the DOM order
		const html = w.html();
		expect(html.indexOf("data-records-warning")).toBeLessThan(html.indexOf("data-row="));
		expect(html.indexOf("data-records-warning")).toBeLessThan(
			html.indexOf("data-records-primary")
		);
	});

	it("shows no warning block when the check found nothing", async () => {
		const w = await mountCard(3);
		expect(w.find("[data-records-warning]").exists()).toBe(false);
		expect(w.find("[data-records-banner]").exists()).toBe(false);
	});

	// Break: a record's child tables, hidden fields and dropped columns are approved without being seen.
	it("a row with child tables or hidden fields is marked, and its detail shows all of it", async () => {
		const card = taskCard(3);
		card.records[1].extra = 4;
		card.records[1].tables = [
			{
				label: "Depends On",
				count: 3,
				columns: ["Task", "Subject"],
				rows: [{ cells: ["TASK-1", "First"] }, { cells: ["TASK-2", "Second"] }],
				extra: 1,
				extra_columns: 2,
				unknown_columns: 1,
			},
		];
		api.rowsState.mockResolvedValue(state());
		const w = mount(RecordsCard, { props: { card, token: "tok", conversation: "c1" } });
		await flushPromises();
		expect(w.find('[data-row="0"] [data-row-more]').exists()).toBe(false);
		expect(w.find('[data-row="1"] [data-row-more]').text()).toBe("1 table");
		await w.find('[data-row="1"] .rc-subject').trigger("click");
		const detail = w.find("[data-row-detail]").text();
		expect(detail).toContain("+4 more fields");
		expect(detail).toContain("Depends On");
		expect(detail).toContain("3 rows");
		expect(detail).toContain("TASK-2");
		expect(w.find("[data-row-table-note]").text()).toBe(
			"+1 more rows \u00b7 +2 more columns \u00b7 1 unrecognized field ignored"
		);
	});

	// Break: a refusal after the first rows leaves the screen on stale rows, or the settled card on screen.
	it("a refusal mid-run keeps the rows made, stops, and hands an ended card to the host", async () => {
		const w = await mountCard(3);
		const refused = {
			ok: false,
			error: { message: "This card was closed." },
			pa_status: "Executed",
			rows: { 0: { s: "created", name: "TASK-0", doctype: "Task" } },
			counts: {},
		};
		api.confirmRows.mockResolvedValueOnce(
			state({ 0: { s: "created", name: "TASK-0", doctype: "Task" } })
		);
		api.confirmRows.mockResolvedValueOnce(refused);
		await w.find("[data-records-primary]").trigger("click");
		await flushPromises();
		expect(api.confirmRows).toHaveBeenCalledTimes(2);
		expect(w.emitted("ended")).toEqual([[refused]]);
		expect(w.find('[data-row="0"]').attributes("data-row-state")).toBe("created");
		expect(w.text()).toContain("This card was closed.");
	});

	describe("in the background (more rows than card.background_over)", () => {
		const big = (n, extra = {}) => taskCard(n, { background_over: 20, ...extra });
		const mountBig = async (n, rows = {}, run = null, extra = {}) => {
			api.rowsState.mockResolvedValue({ ok: true, data: { rows, counts: {}, run } });
			const w = mount(RecordsCard, {
				props: { card: big(n, extra), token: "tok", conversation: "c1" },
			});
			await flushPromises();
			return w;
		};
		const reply = (rows, run) => ({ ok: true, data: { rows, counts: {}, run } });
		const made = (n) =>
			Object.fromEntries(
				Array.from({ length: n }, (_, i) => [i, { s: "created", name: `TASK-${i}` }])
			);
		beforeEach(() => vi.useFakeTimers());
		afterEach(() => vi.useRealTimers());

		// Break: Create all over the limit still loops in the browser, so closing the tab stops it.
		it("Create all makes one start_rows call for the ticked rows and no confirm_rows", async () => {
			const w = await mountBig(30);
			await w.find('[data-row="29"] input[type=checkbox]').setValue(false);
			api.markRows.mockResolvedValue(reply({ 29: { s: "removed" } }, null));
			api.startRows.mockResolvedValue(
				reply({ 29: { s: "removed" } }, { state: "queued", total: 29, done: 0, failed: 0 })
			);
			await w.find("[data-records-primary]").trigger("click");
			await flushPromises();
			expect(api.markRows).toHaveBeenCalledWith("tok", "c1", [29], "removed");
			expect(api.startRows).toHaveBeenCalledTimes(1);
			expect(api.startRows.mock.calls[0][2]).toEqual(
				Array.from({ length: 29 }, (_, i) => i)
			);
			expect(api.confirmRows).not.toHaveBeenCalled();
			expect(w.find("[data-records-primary]").text()).toBe("Starting");
			w.unmount();
		});

		// Break: the limit is off by one, or an old card with no limit goes to the background.
		it("20 rows and a card without the limit keep the row loop", async () => {
			api.confirmRows.mockImplementation(async (t, c, rows) =>
				reply({ [rows[0]]: { s: "created", name: "T" } }, null)
			);
			const at = await mountBig(20);
			await at.find("[data-records-primary]").trigger("click");
			await flushPromises();
			expect(api.confirmRows).toHaveBeenCalledTimes(20);
			expect(api.startRows).not.toHaveBeenCalled();
			api.confirmRows.mockClear();
			api.rowsState.mockResolvedValue(reply({}, null));
			const old = mount(RecordsCard, {
				props: { card: taskCard(30), token: "tok", conversation: "c1" },
			});
			await flushPromises();
			await old.find("[data-records-primary]").trigger("click");
			await flushPromises();
			expect(api.confirmRows).toHaveBeenCalledTimes(30);
			expect(api.startRows).not.toHaveBeenCalled();
		});

		// Break: a reload during a run shows an idle review card that nobody updates.
		it("a reload during a run shows the progress and keeps polling until the run is over", async () => {
			const w = await mountBig(30, made(5), {
				state: "running",
				total: 30,
				done: 5,
				failed: 0,
			});
			expect(w.emitted("started")).toHaveLength(1);
			expect(w.find("[data-records-title]").text()).toBe("Creating 30 Tasks");
			expect(w.find("[data-records-count]").text()).toBe("5 of 30 created");
			expect(w.find("[data-records-hint]").text()).toBe("You can close this page");
			api.rowsState.mockClear();
			api.rowsState.mockResolvedValue(
				reply(made(9), { state: "running", total: 30, done: 9, failed: 0 })
			);
			await vi.advanceTimersByTimeAsync(1500);
			expect(api.rowsState).toHaveBeenCalledTimes(1);
			expect(w.find("[data-records-count]").text()).toBe("9 of 30 created");
			// stopped on the server: the made rows stay, the rest wait, and the polling ends
			api.rowsState.mockResolvedValue(reply(made(9), null));
			await vi.advanceTimersByTimeAsync(1500);
			expect(w.find("[data-records-primary]").text()).toBe("Create 21 more");
			api.rowsState.mockClear();
			await vi.advanceTimersByTimeAsync(10000);
			expect(api.rowsState).not.toHaveBeenCalled();
		});

		// Break: the timer outlives the card and polls a settled card for ever.
		it("stops polling when the card goes away", async () => {
			const w = await mountBig(30, made(5), {
				state: "running",
				total: 30,
				done: 5,
				failed: 0,
			});
			w.unmount();
			api.rowsState.mockClear();
			await vi.advanceTimersByTimeAsync(10000);
			expect(api.rowsState).not.toHaveBeenCalled();
		});

		// Break: Stop in the background only flips a local flag, and the job runs on.
		it("Stop asks the server to stop and shows Stopping", async () => {
			const w = await mountBig(30, made(5), {
				state: "running",
				total: 30,
				done: 5,
				failed: 0,
			});
			api.stopRows.mockResolvedValue(
				reply(made(5), { state: "stopping", total: 30, done: 5, failed: 0 })
			);
			await w.find("[data-records-stop]").trigger("click");
			await flushPromises();
			expect(api.stopRows).toHaveBeenCalledWith("tok", "c1");
			expect(w.find("[data-records-primary]").text()).toBe("Stopping");
			expect(w.find("[data-records-stop]").attributes("disabled")).toBeDefined();
			w.unmount();
		});

		// Break: the run ends on the server between two polls and no done card or follow-up comes.
		it("hands a card that ended on the server to the host", async () => {
			const w = await mountBig(30, made(5), {
				state: "running",
				total: 30,
				done: 5,
				failed: 0,
			});
			const done = {
				ok: true,
				pa_status: "Executed",
				data: { rows: made(30), counts: {}, run: null },
			};
			api.rowsState.mockResolvedValue(done);
			await vi.advanceTimersByTimeAsync(1500);
			expect(w.emitted("ended")).toEqual([[done]]);
			api.rowsState.mockClear();
			await vi.advanceTimersByTimeAsync(5000);
			expect(api.rowsState).not.toHaveBeenCalled();
		});

		// Break: every row is made but the reply does not say the card ended, so it sits open for ever.
		it("closes the card itself when the run ends with every row made", async () => {
			const w = await mountBig(30, made(5), {
				state: "running",
				total: 30,
				done: 5,
				failed: 0,
			});
			api.rowsState.mockResolvedValue(reply(made(30), null));
			const done = { ok: true, pa_status: "Executed", data: { rows: made(30), counts: {} } };
			api.finishRows.mockResolvedValue(done);
			await vi.advanceTimersByTimeAsync(1500);
			expect(api.finishRows).toHaveBeenCalledWith("tok", "c1");
			expect(w.emitted("ended")).toEqual([[done]]);
		});

		// Break: failures of a run end on a card with no way to retry them.
		it("a run that ends with failures shows the failed card", async () => {
			const rows = { ...made(30), 3: { s: "failed", error: "Project Agents is closed." } };
			const w = await mountBig(30, rows, null);
			expect(w.find("[data-records-title]").text()).toBe("Created 29 of 30 Tasks");
			expect(w.find("[data-records-primary]").text()).toBe("Retry 1");
		});

		// Break: the line shows on every card, or never, or with a wrong number.
		it("says how many were test-saved only when the card carries it", async () => {
			const w = await mountBig(30, {}, null, { checked: 20 });
			expect(w.find("[data-records-hint]").text()).toBe(
				"First 20 checked. The rest are checked as they are created."
			);
			expect((await mountBig(30)).find("[data-records-hint]").text()).toBe(
				"Scroll for all 30"
			);
		});
	});
});

describe("the side preview", () => {
	const invoices = (n = 7) => {
		const card = taskCard(n);
		card.summary = {
			title: "Customer",
			count: "Items",
			date: "Due Date",
			total: "Grand Total",
		};
		card.records.forEach((r, i) => {
			r.title = `Customer ${i}`;
			r.summary = { count: 2, date: "12-01-2027" };
		});
		return card;
	};
	const seen = (i) => ({
		fields: [{ label: "Customer", value: `Customer ${i}` }],
		tables: [],
		more: 0,
		totals: [
			{ label: "GST", value: "₹ 18.00" },
			{ label: "Grand Total", value: `₹ ${i}18.00` },
		],
		total: `₹ ${i}18.00`,
		error: i === 2 ? "Customer 2 is disabled" : "",
		checked: i !== 2,
	});
	let host;
	const dock = (width) => {
		host = document.createElement("div");
		Object.defineProperty(host, "clientWidth", { value: width });
		host.innerHTML = '<div id="jv-record-dock"></div>';
		document.body.append(host);
	};
	const panel = () => document.querySelector("[data-record-preview]");
	const press = async (name) => {
		panel().querySelector(`[data-preview-${name}]`).click();
		await flushPromises();
	};
	beforeEach(() => {
		api.rowsPreview.mockImplementation(async (t, c, rows) => ({
			ok: true,
			data: { previews: Object.fromEntries(rows.map((i) => [i, seen(i)])) },
		}));
	});
	afterEach(() => host && host.remove());

	// Break: the panel shows another row's values, or the arrows leave the list's order.
	it("opens beside the chat at 1 : 1.618 and the arrows walk the rows", async () => {
		dock(1220);
		const w = await mountCard(7, {}, { card: invoices() });
		await w.find('[data-row="1"] .rc-subject').trigger("click");
		await flushPromises();
		expect(panel().style.width).toBe("466px");
		expect(w.find("[data-row-detail]").exists()).toBe(false);
		expect(panel().textContent).toContain("₹ 118.00");
		await press("next");
		expect(panel().textContent).toContain("Customer 2 is disabled");
		expect(panel().querySelector("[data-preview-position]").textContent).toBe("3 of 7");
		await press("close");
		expect(panel()).toBe(null);
		w.unmount();
	});

	// Break: Create in the panel bypasses the card, so a double click makes two records.
	it("its buttons are the card's own calls, for this row only", async () => {
		dock(1220);
		const w = await mountCard(7, {}, { card: invoices() });
		await w.find('[data-row="1"] .rc-subject').trigger("click");
		await flushPromises();
		api.confirmRows.mockImplementation(async () =>
			state({ 1: { s: "created", doctype: "Task", name: "T-1" } })
		);
		panel().querySelector("[data-preview-create]").click();
		panel().querySelector("[data-preview-create]").click();
		await flushPromises();
		expect(api.confirmRows.mock.calls).toEqual([["tok", "c1", [1]]]);
		expect(panel().textContent).toContain("T-1");
		w.unmount();
		expect(panel()).toBe(null); // the card ended: no panel is left behind
	});

	// Break: a narrow window squeezes the chat, or a row cannot be opened there at all.
	it("without room the row opens in the list, as before", async () => {
		dock(1000);
		const w = await mountCard(7, {}, { card: invoices() });
		await w.find('[data-row="1"] .rc-subject').trigger("click");
		expect(panel()).toBe(null);
		expect(w.find("[data-row-detail]").exists()).toBe(true);
		w.unmount();
	});
});
