import { describe, it, expect, vi, beforeEach } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";

const api = vi.hoisted(() => ({
	listRoutines: vi.fn(),
	setRoutineEnabled: vi.fn(),
	runRoutineNow: vi.fn(),
	getRun: vi.fn(),
	copyRoutine: vi.fn(),
	deleteRoutine: vi.fn(),
}));
vi.mock("@/api/agentsFramework", () => api);
vi.mock("frappe-ui", async () => (await import("./frappeUiStubs.js")).stubs);
import { confirmCalls } from "./frappeUiStubs.js";
import { toast } from "frappe-ui";
vi.mock("./RoutineRunDrawer.vue", () => ({
	default: {
		name: "RoutineRunDrawer",
		props: ["modelValue", "run"],
		template: `<div v-if="modelValue" class="drawer" :data-run="run && run.name" />`,
	},
}));

import AgentRoutinesSection from "./AgentRoutinesSection.vue";

const routine = (name, extra = {}) => ({
	name,
	agent: "a1",
	title: `Routine ${name}`,
	enabled: false,
	version: 1,
	trigger: { type: "manual" },
	steps: [{ step_no: 1, step: "query", label: "Read overdue invoices", params: {} }],
	is_owner: true,
	is_template: false,
	last_run: { name: "run1", status: "completed", finished_at: "2026-11-27 09:00:00" },
	next_run_at: null,
	...extra,
});

beforeEach(() => {
	Object.values(api).forEach((f) => f.mockReset());
	api.listRoutines.mockResolvedValue([routine("r1"), routine("r2", { last_run: null })]);
});

// Run now and Delete sit in the small "More" menu of a row.
const menu = async (w, row = 0) => {
	await w.findAll(".dropdown-trigger")[row].trigger("click");
	return {
		runNow: () => w.find("[data-option='Run now']"),
		del: () => w.find("[data-option='Delete']"),
	};
};

describe("AgentRoutinesSection", () => {
	it("loads the routines of the agent and shows steps in words", async () => {
		const w = mount(AgentRoutinesSection, {
			props: { agent: { name: "a1", can_edit: true } },
		});
		await flushPromises();
		expect(api.listRoutines).toHaveBeenCalledWith("a1");
		expect(w.text()).toContain("Routine r1");
		// a switched-off routine says Paused, a switched-on one says when it runs
		expect(w.text()).toContain("Paused");
		expect(w.text()).not.toContain("When you run it");
	});

	it("an enabled routine says when it runs", async () => {
		api.listRoutines.mockResolvedValue([routine("r1", { enabled: true })]);
		const w = mount(AgentRoutinesSection, {
			props: { agent: { name: "a1", can_edit: true } },
		});
		await flushPromises();
		expect(w.text()).toContain("When you run it");
		expect(w.text()).not.toContain("Paused");
	});

	it("a routine that needs a clearer step or asks first says so in its line", async () => {
		api.listRoutines.mockResolvedValue([
			routine("r1", { needs_fix: "Step 2: which ToDo should it update?" }),
			routine("r2", { enabled: true, ask_first: 1 }),
		]);
		const w = mount(AgentRoutinesSection, {
			props: { agent: { name: "a1", can_edit: true } },
		});
		await flushPromises();
		expect(w.text()).toContain("Needs a clearer step");
		expect(w.text()).toContain("When you run it. Asks you before changes");
	});

	it("a row is a clock, the title, a muted line, the Switch and a More menu, as a soft card", async () => {
		const w = mount(AgentRoutinesSection, {
			props: { agent: { name: "a1", can_edit: true } },
		});
		await flushPromises();
		expect(w.find("h3").text()).toBe("Routines");
		const card = w.find(".rounded-xl");
		expect(card.classes()).toContain("bg-surface-gray-1");
		expect(card.classes()).not.toContain("border");
		const row = card.findAll(":scope > div")[0];
		expect(row.find("i").exists()).toBe(true); // the clock
		expect(row.text()).toContain("Routine r1");
		expect(row.find("input.toggle").exists()).toBe(true);
		expect(
			row.find(".dropdown [data-label='More'][data-icon='more-horizontal']").exists()
		).toBe(true);
		// the row itself shows no Run now or Delete
		expect(row.find("[data-label='Run now']").exists()).toBe(false);
		expect(row.find("[data-label='Delete']").exists()).toBe(false);
	});

	it("the More menu offers Run now and Delete", async () => {
		const w = mount(AgentRoutinesSection, {
			props: { agent: { name: "a1", can_edit: true } },
		});
		await flushPromises();
		const m = await menu(w);
		expect(m.runNow().exists()).toBe(true);
		expect(m.del().exists()).toBe(true);
	});

	it("shows no steps list and no step ids: a routine is its title and when it runs", async () => {
		const w = mount(AgentRoutinesSection, {
			props: { agent: { name: "a1", can_edit: true } },
		});
		await flushPromises();
		expect(w.find("ol").exists()).toBe(false);
		expect(w.text()).not.toContain("Read overdue invoices");
		expect(w.text()).not.toContain("query");
	});

	it("says when a scheduled routine runs", async () => {
		api.listRoutines.mockResolvedValue([
			routine("r1", { enabled: true, trigger: { type: "schedule", cron: "30 9 * * 1-5" } }),
		]);
		const w = mount(AgentRoutinesSection, {
			props: { agent: { name: "a1", can_edit: true } },
		});
		await flushPromises();
		expect(w.text()).toContain("Every weekday at 9:30 AM");
	});

	it("New routine hands a sentence to the composer and sends nothing", async () => {
		const w = mount(AgentRoutinesSection, {
			props: { agent: { name: "a1", can_edit: true } },
		});
		await flushPromises();
		await w.find("[data-label='New routine']").trigger("click");
		expect(w.emitted("ask")[0]).toEqual(["Help me add a routine to this agent."]);
	});

	it("has no New routine without a thread (nothing to type into)", async () => {
		const w = mount(AgentRoutinesSection, {
			props: { agent: { name: "a1", can_edit: true }, thread: false },
		});
		await flushPromises();
		expect(w.find("[data-label='New routine']").exists()).toBe(false);
	});

	it("the Switch calls set_routine_enabled", async () => {
		api.setRoutineEnabled.mockResolvedValue(routine("r1", { enabled: true }));
		const w = mount(AgentRoutinesSection, {
			props: { agent: { name: "a1", can_edit: true } },
		});
		await flushPromises();
		await w.find("input.toggle").setValue(true);
		await flushPromises();
		expect(api.setRoutineEnabled).toHaveBeenCalledWith("r1", true);
	});

	it("a template row has only Copy to my routines, which copies and reloads", async () => {
		api.listRoutines.mockResolvedValue([
			routine("t1", { is_owner: false, is_template: true }),
			routine("r1"),
		]);
		api.copyRoutine.mockResolvedValue(routine("c1"));
		const w = mount(AgentRoutinesSection, {
			props: { agent: { name: "a1", can_edit: false } },
		});
		await flushPromises();
		expect(w.findAll("input.toggle")).toHaveLength(1);
		expect(w.findAll(".dropdown")).toHaveLength(1); // only the own routine has the menu
		const copy = w.findAll("[data-label='Copy to my routines']");
		expect(copy).toHaveLength(1);
		await copy[0].trigger("click");
		await flushPromises();
		expect(api.copyRoutine).toHaveBeenCalledWith("t1");
		expect(api.listRoutines).toHaveBeenCalledTimes(2);
	});

	it("an own row of a shared user keeps Switch and Run now", async () => {
		const w = mount(AgentRoutinesSection, {
			props: { agent: { name: "a1", can_edit: false } },
		});
		await flushPromises();
		expect(w.find("input.toggle").exists()).toBe(true);
		expect((await menu(w)).runNow().exists()).toBe(true);
	});

	it("a row you do not own and that is no template has no controls", async () => {
		api.listRoutines.mockResolvedValue([routine("r1", { is_owner: false })]);
		const w = mount(AgentRoutinesSection, {
			props: { agent: { name: "a1", can_edit: false } },
		});
		await flushPromises();
		expect(w.find("input.toggle").exists()).toBe(false);
		expect(w.find(".dropdown").exists()).toBe(false);
		expect(w.find("[data-label='Run now']").exists()).toBe(false);
	});

	it("Run now calls run_routine_now", async () => {
		api.runRoutineNow.mockResolvedValue({ name: "run9", status: "queued", steps: [] });
		const w = mount(AgentRoutinesSection, {
			props: { agent: { name: "a1", can_edit: true } },
		});
		await flushPromises();
		await (await menu(w)).runNow().trigger("click");
		await flushPromises();
		expect(api.runRoutineNow).toHaveBeenCalledWith("r1");
	});

	it("shows an empty state with no routines", async () => {
		api.listRoutines.mockResolvedValue([]);
		const w = mount(AgentRoutinesSection, {
			props: { agent: { name: "a1", can_edit: true } },
		});
		await flushPromises();
		expect(w.text()).toContain("No routines yet");
	});

	it("each own routine has a Delete button that asks first, then calls delete_routine", async () => {
		api.listRoutines.mockResolvedValue([
			routine("r1"),
			routine("t1", { is_owner: false, is_template: true }),
		]);
		api.deleteRoutine.mockResolvedValue({ name: "r1" });
		const w = mount(AgentRoutinesSection, {
			props: { agent: { name: "a1", can_edit: true } },
		});
		await flushPromises();
		expect(w.findAll(".dropdown")).toHaveLength(1);
		confirmCalls.length = 0;
		await (await menu(w)).del().trigger("click");
		expect(api.deleteRoutine).not.toHaveBeenCalled();
		expect(w.find(".dialog").text()).toContain("Delete Routine r1?");
		api.listRoutines.mockClear();
		await w.find(".dialog [data-label='Delete']").trigger("click");
		await flushPromises();
		expect(api.deleteRoutine).toHaveBeenCalledWith("r1");
		expect(api.listRoutines).toHaveBeenCalled();
	});

	it("closes the dialog and drops the row at once, before the server answers", async () => {
		let finish;
		api.deleteRoutine.mockReturnValue(new Promise((resolve) => (finish = resolve)));
		const w = mount(AgentRoutinesSection, {
			props: { agent: { name: "a1", can_edit: true } },
		});
		await flushPromises();
		expect(w.text()).toContain("Routine r1");
		await (await menu(w)).del().trigger("click");
		const done = w.find(".dialog [data-label='Delete']").trigger("click");
		await flushPromises();
		expect(w.find(".dialog").exists()).toBe(false);
		expect(w.text()).not.toContain("Routine r1");
		api.listRoutines.mockResolvedValue([]);
		finish({ name: "r1" });
		await done;
		await flushPromises();
		expect(w.text()).toContain("No routines yet");
	});

	it("shows the server's refusal in a toast and keeps the routine", async () => {
		const err = vi.spyOn(toast, "error");
		api.deleteRoutine.mockRejectedValue(new Error("This routine has a run in progress."));
		const w = mount(AgentRoutinesSection, {
			props: { agent: { name: "a1", can_edit: true } },
		});
		await flushPromises();
		await (await menu(w)).del().trigger("click");
		await w.find(".dialog [data-label='Delete']").trigger("click");
		await flushPromises();
		expect(err).toHaveBeenCalled();
		expect(w.text()).toContain("Routine r1");
	});

	it("Cancel on the delete dialog deletes nothing", async () => {
		const w = mount(AgentRoutinesSection, {
			props: { agent: { name: "a1", can_edit: true } },
		});
		await flushPromises();
		await (await menu(w)).del().trigger("click");
		await w.find(".dialog [data-label='Cancel']").trigger("click");
		expect(w.find(".dialog").exists()).toBe(false);
		expect(api.deleteRoutine).not.toHaveBeenCalled();
	});

	it("reloads when the run view closes", async () => {
		api.runRoutineNow.mockResolvedValue({ name: "run1", status: "queued", steps: [] });
		const w = mount(AgentRoutinesSection, {
			props: { agent: { name: "a1", can_edit: true } },
		});
		await flushPromises();
		await (await menu(w)).runNow().trigger("click");
		await flushPromises();
		api.listRoutines.mockClear();
		const drawer = w.findComponent({ name: "RoutineRunDrawer" });
		drawer.vm.$emit("changed", { name: "run1", status: "completed" });
		await flushPromises();
		expect(api.listRoutines).not.toHaveBeenCalled();
		drawer.vm.$emit("update:modelValue", false);
		await flushPromises();
		expect(api.listRoutines).toHaveBeenCalled();
	});
});
