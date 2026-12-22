import { beforeEach, describe, expect, it, vi } from "vitest";
vi.mock("frappe-ui", async () => await import("@/test/frappeUiStubs.js"));
vi.mock("@/api", () => ({
	rowsState: vi.fn(),
	confirmRows: vi.fn(),
	markRows: vi.fn(),
	finishRows: vi.fn(),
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
		expect(w.find("[data-records-count]").exists()).toBe(true);
		expect(w.find("[data-records-count]").text()).toBe("1 of 3 created");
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
});
