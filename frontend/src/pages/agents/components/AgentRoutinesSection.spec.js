import { describe, it, expect, vi, beforeEach } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";

const api = vi.hoisted(() => ({
	listRoutines: vi.fn(),
	setRoutineEnabled: vi.fn(),
	setRoutineAppsByItselfOff: vi.fn(),
	runRoutineNow: vi.fn(),
	tryRoutine: vi.fn(),
	getRun: vi.fn(),
	copyRoutine: vi.fn(),
	deleteRoutine: vi.fn(),
	getRoutineStart: vi.fn(),
	setRoutineStart: vi.fn(),
	makeRoutineSecret: vi.fn(),
	listMyApps: vi.fn(),
	getRoutineSuggestions: vi.fn(),
	describeOwnRoutine: vi.fn(),
	dismissRoutineSuggestions: vi.fn(),
}));
vi.mock("@/api/agentsFramework", () => api);
const push = vi.hoisted(() => vi.fn());
vi.mock("vue-router", () => ({ useRouter: () => ({ push }) }));
vi.mock("@/api", () => ({ searchLink: vi.fn().mockResolvedValue([]) }));
// A run stamped "TODAY" formats like the current day (dayjs() formats ""), any other stamp does not.
vi.mock("frappe-ui", async () => {
	const { stubs } = await import("./frappeUiStubs.js");
	return {
		...stubs,
		dayjsLocal: (d) => ({
			fromNow: () => "5 minutes ago",
			format: () => (d === "TODAY" ? "" : String(d)),
		}),
	};
});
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

// Edit steps and Delete sit in the small "More" menu of a row.
const menu = async (w, row = 0) => {
	const rows = w
		.findAll(".dropdown-trigger")
		.filter((t) => !t.find("[data-new-routine]").exists());
	await rows[row].trigger("click");
	return {
		editSteps: () => w.find("[data-option='Edit steps']"),
		del: () => w.find("[data-option='Delete']"),
	};
};

describe("AgentRoutinesSection", () => {
	it("a live agent with no routine offers the first one, and Start in chat sends it", async () => {
		api.listRoutines.mockResolvedValue([]);
		api.getRoutineSuggestions.mockResolvedValue({ state: "", routines: [] });
		api.describeOwnRoutine.mockResolvedValue({ state: "started", message: "Do a job" });
		const w = mount(AgentRoutinesSection, {
			props: { agent: { name: "a1", is_owner: true } },
		});
		await flushPromises();
		expect(w.find("[data-first-routine]").text()).toContain("Set up its first routine");
		await w.find("[data-start-in-chat]").trigger("click");
		await flushPromises();
		expect(api.describeOwnRoutine).toHaveBeenCalledWith("a1");
		expect(w.emitted("send")).toEqual([["Do a job"]]);
	});

	it("an own row has one button: Try it where the server needs a try, else Run now", async () => {
		api.listRoutines.mockResolvedValue([
			routine("r1", { try: { must: true, tried: false, right: false } }),
			routine("r2", { enabled: true, try: { must: true, tried: false, right: false } }),
			routine("r3", { try: { must: false, tried: false, right: false } }),
		]);
		const w = mount(AgentRoutinesSection, { props: { agent: { name: "a1", draft: false } } });
		await flushPromises();
		await w.find("[data-view-all]").trigger("click");
		const nameOf = (b) => b.element.closest("div.flex").textContent.match(/Routine r\d/)[0];
		expect(w.findAll("[data-try-it]").map(nameOf)).toEqual(["Routine r1"]);
		expect(w.findAll("[data-run-now]").map(nameOf).sort()).toEqual([
			"Routine r2",
			"Routine r3",
		]);
		const hinted = w
			.findAll("[data-try-hint]")
			.map((h) => h.element.parentElement.textContent);
		// r2 is on already and r3 need not be tried: only r1 waits for its try
		expect(hinted).toHaveLength(1);
		expect(hinted[0]).toContain("Routine r1");
		expect(w.find("[data-try-hint]").text()).toBe("Try it before it runs");
	});

	it("a draft's switch means include it at go live, and says so", async () => {
		api.listRoutines.mockResolvedValue([routine("r1", { practice: { included: false } })]);
		api.setRoutineEnabled.mockResolvedValue(routine("r1", { practice: { included: true } }));
		const w = mount(AgentRoutinesSection, { props: { agent: { name: "a1", draft: true } } });
		await flushPromises();
		expect(w.text()).toContain("Off");
		const ok = vi.spyOn(toast, "success");
		await w.find("input.toggle").setValue(true);
		await flushPromises();
		expect(api.setRoutineEnabled).toHaveBeenCalledWith("r1", true);
		expect(ok).toHaveBeenCalledWith("It starts when the agent goes live.");
		// never tried: go live will not start it, and the row must not promise that
		expect(w.text()).toContain("Try it before it runs");
		expect(w.text()).not.toContain("starts when live");
		api.listRoutines.mockResolvedValue([
			routine("r1", {
				practice: { included: true, right: true },
				try: { must: false, tried: true, right: true },
			}),
		]);
		await w.setProps({ tick: 1 });
		await flushPromises();
		expect(w.text()).toContain("starts when live");
	});

	it("a live agent with routines all off and untried offers Try its first routine", async () => {
		const untried = { try: { must: true, tried: false, right: false }, last_run: null };
		api.listRoutines.mockResolvedValue([routine("r1", untried), routine("r2", untried)]);
		api.getRoutineSuggestions.mockResolvedValue({ state: "", routines: [] });
		api.tryRoutine.mockResolvedValue({ name: "run3", status: "queued", trigger: "dry_run" });
		const w = mount(AgentRoutinesSection, {
			props: { agent: { name: "a1", is_owner: true, draft: false } },
		});
		await flushPromises();
		const card = w.find("[data-first-try]");
		expect(card.text()).toContain("Try its first routine");
		expect(card.text()).toContain("It shows what it would do. Nothing is changed or sent.");
		await card.find("[data-first-try-start]").trigger("click");
		await flushPromises();
		expect(api.tryRoutine).toHaveBeenCalledWith("r1");
		expect(w.find(".drawer").attributes("data-run")).toBe("run3");
		// once one is on, the card is gone
		api.listRoutines.mockResolvedValue([
			routine("r1", { ...untried, enabled: true }),
			routine("r2", untried),
		]);
		await w.setProps({ tick: 1 });
		await flushPromises();
		expect(w.find("[data-first-try]").exists()).toBe(false);
	});

	it("Not now on Try its first routine hides it for good", async () => {
		const untried = { try: { must: true, tried: false, right: false }, last_run: null };
		api.listRoutines.mockResolvedValue([routine("r1", untried)]);
		api.getRoutineSuggestions.mockResolvedValue({ state: "", routines: [] });
		api.dismissRoutineSuggestions.mockResolvedValue({ state: "dismissed" });
		// the server answers "dismissed" from then on (the same state as the first-routine offer)
		api.getRoutineSuggestions.mockResolvedValueOnce({ state: "", routines: [] });
		api.getRoutineSuggestions.mockResolvedValue({ state: "dismissed", routines: [] });
		const w = mount(AgentRoutinesSection, {
			props: { agent: { name: "a1", is_owner: true, draft: false } },
		});
		await flushPromises();
		await w.find("[data-first-try] [data-offer-not-now]").trigger("click");
		await flushPromises();
		expect(api.dismissRoutineSuggestions).toHaveBeenCalledWith("a1");
		expect(w.find("[data-first-try]").exists()).toBe(false);
	});

	it("loads the routines of the agent and shows steps in words", async () => {
		const w = mount(AgentRoutinesSection, {
			props: { agent: { name: "a1", can_edit: true } },
		});
		await flushPromises();
		expect(api.listRoutines).toHaveBeenCalledWith("a1");
		expect(w.text()).toContain("Routine r1");
		// a switched-off routine says Off, a switched-on one says when it runs
		expect(w.text()).toContain("Off");
		expect(w.text()).not.toContain("When you run it");
	});

	it("an enabled routine says when it runs", async () => {
		api.listRoutines.mockResolvedValue([routine("r1", { enabled: true })]);
		const w = mount(AgentRoutinesSection, {
			props: { agent: { name: "a1", can_edit: true } },
		});
		await flushPromises();
		expect(w.text()).toContain("When you run it");
		expect(w.text()).not.toContain("Off");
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
		// the row itself shows no Delete
		expect(row.find("[data-label='Delete']").exists()).toBe(false);
	});

	it("the More menu offers Edit steps and Delete", async () => {
		const w = mount(AgentRoutinesSection, {
			props: { agent: { name: "a1", can_edit: true } },
		});
		await flushPromises();
		const m = await menu(w);
		expect(m.editSteps().exists()).toBe(true);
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
			routine("r1", {
				enabled: true,
				trigger: {
					type: "schedule",
					cron: "30 9 * * 1-5",
					when: "Every weekday at 9:30 AM",
				},
			}),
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
		await w.find("[data-new-routine]").trigger("click");
		await w.find("[data-option='Tell Jarvis in the chat']").trigger("click");
		expect(w.emitted("ask")[0]).toEqual(["Help me add a routine to this agent."]);
	});

	it("opens the routine page for a new routine and for the steps of one", async () => {
		const page = (routine) => ({ name: "RoutineBuilder", params: { agent: "a1", routine } });
		const w = mount(AgentRoutinesSection, {
			props: { agent: { name: "a1", can_edit: true }, thread: false },
		});
		await flushPromises();
		await w.find("[data-new-routine]").trigger("click"); // no chat to ask: straight to the page
		expect(push).toHaveBeenLastCalledWith(page("new"));
		await (await menu(w)).editSteps().trigger("click");
		expect(push).toHaveBeenLastCalledWith(page("r1"));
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

	it("the Switch says Switched on. and Switched off.", async () => {
		const ok = vi.spyOn(toast, "success");
		api.setRoutineEnabled.mockResolvedValueOnce(routine("r1", { enabled: true }));
		const w = mount(AgentRoutinesSection, {
			props: { agent: { name: "a1", can_edit: true } },
		});
		await flushPromises();
		await w.find("input.toggle").setValue(true);
		await flushPromises();
		expect(ok).toHaveBeenLastCalledWith("Switched on.");
		api.setRoutineEnabled.mockResolvedValueOnce(routine("r1", { enabled: false }));
		await w.find("input.toggle").setValue(false);
		await flushPromises();
		expect(ok).toHaveBeenLastCalledWith("Switched off.");
	});

	it("a switch-on the app check refused shows its sentence and stays off", async () => {
		const ok = vi.spyOn(toast, "success");
		const bad = vi.spyOn(toast, "error");
		const text = "Jarvis could not reach Gmail just now. Try again in a few minutes.";
		api.setRoutineEnabled.mockResolvedValueOnce(
			routine("r1", { enabled: false, watch: { ok: false, code: "unreachable", text } })
		);
		const w = mount(AgentRoutinesSection, {
			props: { agent: { name: "a1", can_edit: true } },
		});
		await flushPromises();
		ok.mockClear();
		await w.find("input.toggle").setValue(true);
		await flushPromises();
		expect(bad).toHaveBeenLastCalledWith(text);
		expect(ok).not.toHaveBeenCalled();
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
		expect(w.findAll("[data-label='More']")).toHaveLength(1); // only the own routine has the menu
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
		expect(w.find("[data-run-now]").exists()).toBe(true);
	});

	it("a row you do not own and that is no template has no controls", async () => {
		api.listRoutines.mockResolvedValue([routine("r1", { is_owner: false })]);
		const w = mount(AgentRoutinesSection, {
			props: { agent: { name: "a1", can_edit: false } },
		});
		await flushPromises();
		expect(w.find("input.toggle").exists()).toBe(false);
		expect(w.find("[data-label='More']").exists()).toBe(false);
		expect(w.find("[data-label='Run now']").exists()).toBe(false);
	});

	it("Run now calls run_routine_now", async () => {
		api.runRoutineNow.mockResolvedValue({ name: "run9", status: "queued", steps: [] });
		const w = mount(AgentRoutinesSection, {
			props: { agent: { name: "a1", can_edit: true } },
		});
		await flushPromises();
		await w.find("[data-run-now]").trigger("click");
		await flushPromises();
		expect(api.runRoutineNow).toHaveBeenCalledWith("r1");
	});

	it("the row's Try it calls try_routine for that routine and opens the run", async () => {
		api.listRoutines.mockResolvedValue([routine("r1", { try: { must: true } })]);
		api.tryRoutine.mockResolvedValue({
			name: "run7",
			status: "queued",
			trigger: "dry_run",
			steps: [],
		});
		const w = mount(AgentRoutinesSection, {
			props: { agent: { name: "a1", can_edit: true } },
		});
		await flushPromises();
		await w.find("[data-try-it]").trigger("click");
		await flushPromises();
		expect(api.tryRoutine).toHaveBeenCalledWith("r1");
		expect(w.find(".drawer").attributes("data-run")).toBe("run7");
	});

	it("a draft's routine is only tried, also when nothing says it must", async () => {
		const w = mount(AgentRoutinesSection, { props: { agent: { name: "a1", draft: true } } });
		await flushPromises();
		expect(w.find("[data-try-it]").exists()).toBe(true);
		expect(w.find("[data-run-now]").exists()).toBe(false);
	});

	it("an error from Try it shows like Run now's", async () => {
		api.listRoutines.mockResolvedValue([routine("r1", { try: { must: true } })]);
		api.tryRoutine.mockRejectedValue(new Error("nope"));
		const spy = vi.spyOn(toast, "error");
		const w = mount(AgentRoutinesSection, {
			props: { agent: { name: "a1", can_edit: true } },
		});
		await flushPromises();
		await w.find("[data-try-it]").trigger("click");
		await flushPromises();
		expect(spy).toHaveBeenCalled();
		expect(w.find(".drawer").exists()).toBe(false);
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
		expect(w.findAll("[data-label='More']")).toHaveLength(1);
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
		await w.find("[data-run-now]").trigger("click");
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

describe("AgentRoutinesSection card: rows, footers, failed runs", () => {
	const four = () => [
		routine("late", { enabled: 1, next_run_at: "2026-12-05 09:00:00", title: "Late" }),
		routine("off", { enabled: 0, next_run_at: null, title: "Off" }),
		routine("soon", { enabled: 1, next_run_at: "2026-12-03 09:00:00", title: "Soon" }),
		routine("none", { enabled: 1, next_run_at: null, title: "Manual" }),
	];
	const mountFour = async (props = {}) => {
		api.listRoutines.mockResolvedValue(four());
		const w = mount(AgentRoutinesSection, {
			props: { agent: { name: "a1", can_edit: true }, ...props },
		});
		await flushPromises();
		return w;
	};
	const titles = (w) =>
		w
			.findAll("[data-section='routines'] .truncate.text-base")
			.map((n) => n.text())
			.filter((t) => ["Late", "Off", "Soon", "Manual"].includes(t));

	it("shows 2 rows by default, the soonest next run first", async () => {
		const w = await mountFour();
		expect(titles(w)).toEqual(["Soon", "Late"]);
	});

	it("View all N routines opens the rest in place, paused last, and Show less folds them", async () => {
		const w = await mountFour();
		const all = w.find("[data-view-all]");
		expect(all.text()).toBe("View all 4 routines");
		await all.trigger("click");
		expect(titles(w)).toEqual(["Soon", "Late", "Manual", "Off"]);
		expect(w.find("[data-view-all]").text()).toBe("Show less");
		await w.find("[data-view-all]").trigger("click");
		expect(titles(w)).toEqual(["Soon", "Late"]);
	});

	it("has no View all with two routines or fewer", async () => {
		const w = mount(AgentRoutinesSection, { props: { agent: { name: "a1" } } });
		await flushPromises();
		expect(w.find("[data-view-all]").exists()).toBe(false);
	});

	it("View runs shows only when the agent has a run, and asks the panel for the Dialog", async () => {
		const none = await mountFour();
		expect(none.find("[data-view-runs]").exists()).toBe(false);
		const w = await mountFour({ hasRuns: true });
		expect(w.find("[data-view-runs]").text()).toBe("View runs");
		await w.find("[data-view-runs]").trigger("click");
		expect(w.emitted("view-runs")).toHaveLength(1);
	});

	it("a failed last run turns the clock into a red x and the line into 'Last run failed today'", async () => {
		api.listRoutines.mockResolvedValue([
			routine("f", {
				enabled: 1,
				last_run: { status: "failed", finished_at: "TODAY" },
			}),
			routine("ok", { enabled: 1, last_run: { status: "completed" } }),
		]);
		const w = mount(AgentRoutinesSection, { props: { agent: { name: "a1" } } });
		await flushPromises();
		const rows = w.findAll("[data-section='routines'] .divide-y > div");
		expect(rows[0].find("i[aria-label='Last run failed']").classes()).toContain(
			"text-ink-red-4"
		);
		expect(rows[0].text()).toContain("Last run failed today");
		expect(rows[0].text()).not.toContain("When you run it");
		expect(rows[1].find("i[aria-label='Last run failed']").exists()).toBe(false);
		expect(rows[1].text()).toContain("When you run it");
	});

	it("a failure from an earlier day says how long ago", async () => {
		api.listRoutines.mockResolvedValue([
			routine("f", { last_run: { status: "failed", finished_at: "2026-11-20 09:00:00" } }),
		]);
		const w = mount(AgentRoutinesSection, { props: { agent: { name: "a1" } } });
		await flushPromises();
		expect(w.text()).toContain("Last run failed 5 minutes ago");
	});
});

describe("AgentRoutinesSection: how it starts and a steady order", () => {
	const mountTwo = async () => {
		api.listRoutines.mockResolvedValue([
			routine("a", { title: "Alpha", enabled: 1, next_run_at: "2026-12-03 09:00:00" }),
			routine("b", { title: "Beta", enabled: 1, next_run_at: "2026-12-04 09:00:00" }),
		]);
		const w = mount(AgentRoutinesSection, {
			props: { agent: { name: "a1", can_edit: true } },
		});
		await flushPromises();
		return w;
	};
	const rowTitles = (w) =>
		w
			.findAll("[data-section='routines'] .truncate.text-base")
			.map((n) => n.text())
			.filter((t) => ["Alpha", "Beta"].includes(t));

	it("the row line is the server's sentence, for every kind", async () => {
		api.listRoutines.mockResolvedValue([
			routine("w", {
				enabled: 1,
				trigger: { type: "webhook", when: "When its web address is called" },
			}),
			routine("c", {
				enabled: 1,
				trigger: { type: "document_event", when: "When a Task is created" },
			}),
		]);
		const w = mount(AgentRoutinesSection, { props: { agent: { name: "a1" } } });
		await flushPromises();
		expect(w.text()).toContain("When its web address is called");
		expect(w.text()).toContain("When a Task is created");
		expect(w.text()).not.toContain("custom schedule");
	});

	it("a routine that acts on its own on outside text says so and offers Always ask first", async () => {
		api.listRoutines.mockResolvedValue([
			routine("r1", { enabled: true, apps_by_itself: 1 }),
			routine("r2", { apps_by_itself: 0 }),
		]);
		const w = mount(AgentRoutinesSection, { props: { agent: { name: "a1" } } });
		await flushPromises();
		expect(w.text()).toContain("When you run it. Acts on its own");
		let m = await menu(w, 0);
		expect(w.find("[data-option='Always ask first']").exists()).toBe(true);
		api.setRoutineAppsByItselfOff.mockResolvedValue(
			routine("r1", { enabled: true, apps_by_itself: 0 })
		);
		await w.find("[data-option='Always ask first']").trigger("click");
		await flushPromises();
		expect(api.setRoutineAppsByItselfOff).toHaveBeenCalledWith("r1");
		expect(toast.success).toHaveBeenCalledWith("It will ask you first.");
		expect(w.text()).not.toContain("Acts on its own");
		// the second routine does not act on its own: no such item in its menu
		m = await menu(w, 1);
		expect(w.find("[data-option='Always ask first']").exists()).toBe(false);
		expect(m.editSteps().exists()).toBe(true);
	});

	it("Always ask first shows the server's refusal and keeps the line", async () => {
		api.listRoutines.mockResolvedValue([routine("r1", { enabled: true, apps_by_itself: 1 })]);
		api.setRoutineAppsByItselfOff.mockRejectedValue(new Error("Not yours"));
		const w = mount(AgentRoutinesSection, { props: { agent: { name: "a1" } } });
		await flushPromises();
		await menu(w, 0);
		await w.find("[data-option='Always ask first']").trigger("click");
		await flushPromises();
		expect(toast.error).toHaveBeenCalled();
		expect(w.text()).toContain("Acts on its own");
	});

	it("the More menu has How it starts, which opens its Dialog for that routine", async () => {
		api.getRoutineStart.mockResolvedValue({
			name: "r1",
			kind: "manual",
			busy: 0,
			schedule: {},
			record_event: {},
			state: {},
			app_event: {},
			webhook: {},
		});
		api.listMyApps.mockResolvedValue({ apps: [] });
		const w = mount(AgentRoutinesSection, { props: { agent: { name: "a1" } } });
		await flushPromises();
		const m = await menu(w);
		// Try it sits on the row itself now, not in the menu
		expect(m.editSteps().exists()).toBe(true);
		expect(w.find("[data-option='Try it']").exists()).toBe(false);
		await w.find("[data-option='How it starts']").trigger("click");
		await flushPromises();
		expect(api.getRoutineStart).toHaveBeenCalledWith("r1");
		expect(w.text()).toContain("How Routine r1 starts");
	});

	it("the More menu has What it does, which lists the steps in plain words", async () => {
		api.listRoutines.mockResolvedValue([
			routine("r1", {
				steps: [
					{
						step_no: 1,
						step: "erp.list",
						label: "",
						params: {},
						words: "Find ToDo records: name.",
						calc: null,
					},
					{
						step_no: 2,
						step: "code.method",
						label: "",
						params: {},
						words: "Calculate reorder_qty for the items of step 1.",
						calc: {
							name: "Reorder qty",
							sentence: "How much to order.",
							settings: [{ label: "Pack size", value: 5 }],
							example: "Level 50, stock 12: order 40.",
						},
					},
				],
			}),
		]);
		const w = mount(AgentRoutinesSection, { props: { agent: { name: "a1" } } });
		await flushPromises();
		await menu(w);
		await w.find("[data-option='What it does']").trigger("click");
		await flushPromises();
		expect(w.find("[data-step='1']").text()).toBe("1. Find ToDo records: name.");
		const calc = w.find("[data-calc]");
		expect(calc.text()).toContain("Reorder qty");
		expect(calc.text()).toContain("Pack size: 5");
		expect(calc.text()).toContain("Example: Level 50, stock 12: order 40.");
	});

	it("switching a routine off keeps every row where it is", async () => {
		const w = await mountTwo();
		expect(rowTitles(w)).toEqual(["Alpha", "Beta"]);
		api.setRoutineEnabled.mockResolvedValue(
			routine("a", { title: "Alpha", enabled: 0, next_run_at: "2026-12-03 09:00:00" })
		);
		await w.findAll("input.toggle")[0].setValue(false);
		await flushPromises();
		// paused routines sort last on a read, but a toggle is not a read
		expect(rowTitles(w)).toEqual(["Alpha", "Beta"]);
	});

	it("a reload with a different server order leaves the rows where they were", async () => {
		const w = await mountTwo();
		expect(rowTitles(w)).toEqual(["Alpha", "Beta"]);
		api.setRoutineEnabled.mockResolvedValue(
			routine("a", { title: "Alpha", enabled: 0, next_run_at: "2026-12-03 09:00:00" })
		);
		// the server now lists Beta first and Alpha paused, and has one new routine
		api.listRoutines.mockResolvedValue([
			routine("b", { title: "Beta", enabled: 1, next_run_at: "2026-12-04 09:00:00" }),
			routine("n", { title: "Newest", enabled: 1, next_run_at: "2026-12-01 09:00:00" }),
			routine("a", { title: "Alpha", enabled: 0, next_run_at: null }),
		]);
		await w.findAll("input.toggle")[0].setValue(false);
		await w.setProps({ tick: 1 });
		await flushPromises();
		expect(rowTitles(w)).toEqual(["Alpha", "Beta"]);
		await w.find("[data-view-all]").trigger("click");
		const all = w
			.findAll("[data-section='routines'] .truncate.text-base")
			.map((n) => n.text())
			.filter((t) => ["Alpha", "Beta", "Newest"].includes(t));
		expect(all).toEqual(["Alpha", "Beta", "Newest"]);
	});
});

describe("Go live reads the routines again", () => {
	it("reads the routines again when the agent stops being a draft", async () => {
		api.listRoutines.mockResolvedValueOnce([routine("r1", { practice: { included: true } })]);
		const w = mount(AgentRoutinesSection, {
			props: { agent: { name: "a1", draft: 1, can_edit: true } },
		});
		await flushPromises();
		expect(w.text()).toContain("Try it before it runs"); // a draft: held for its try
		api.listRoutines.mockResolvedValue([routine("r1", { practice: null, enabled: true })]);
		await w.setProps({ agent: { name: "a1", draft: 0, can_edit: true } });
		await flushPromises();
		expect(api.listRoutines).toHaveBeenCalledTimes(2);
		expect(w.text()).not.toContain("Try it before it runs");
	});
});

describe("AgentRoutinesSection: a run that waits for an answer", () => {
	it("Review takes the place of the run button and opens the request", async () => {
		api.listRoutines.mockResolvedValue([
			routine("r1", {
				enabled: true,
				last_run: { name: "run1", status: "waiting_approval", approval_request: "AP-9" },
			}),
		]);
		const w = mount(AgentRoutinesSection, {
			props: { agent: { name: "a1", is_owner: true, draft: false } },
		});
		await flushPromises();
		expect(w.find("[data-waiting]").text()).toBe("Waiting for you");
		expect(w.find("[data-run-now]").exists()).toBe(false);
		expect(w.find("[data-try-it]").exists()).toBe(false);
		await w.find("[data-review]").trigger("click");
		expect(push).toHaveBeenCalledWith({ name: "ApprovalDetail", params: { id: "AP-9" } });
	});
});
