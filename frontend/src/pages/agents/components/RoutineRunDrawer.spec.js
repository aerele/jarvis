import { describe, it, expect, vi, beforeEach } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";

const api = vi.hoisted(() => ({ retryRun: vi.fn(), stopRun: vi.fn(), getRun: vi.fn() }));
const approvals = vi.hoisted(() => ({ decideApproval: vi.fn() }));
vi.mock("@/api/agentsFramework", () => api);
vi.mock("@/api", () => approvals);
vi.mock("frappe-ui", async () => (await import("./frappeUiStubs.js")).stubs);

import RoutineRunDrawer from "./RoutineRunDrawer.vue";

const run = (status, extra = {}) => ({
	name: "run1",
	routine: "r1",
	status,
	trigger: "manual",
	run_user: "a@b.c",
	started_at: "2026-11-27 09:00:00",
	finished_at: "2026-11-27 09:00:05",
	error: "",
	steps: [
		{ step_no: 1, step: "query", status: "ok", model_used: "openai/gpt-5", run_as: "a@b.c", duration_ms: 1200, output_summary: "12 invoices", label: "Read overdue invoices", error: null, input_summary: "Status is overdue" },
		{ step_no: 2, step: "notify", status: "error", model_used: "", run_as: "a@b.c", duration_ms: 30, output_summary: "", label: "Tell the owner", error: "The mail server refused the message.", input_summary: "" },
	],
	...extra,
});

const gate = (extra = {}) => ({
	name: "ar1",
	status: "Pending",
	can_act: 1,
	items: [
		{ customer: "Acme", amount: "1,200" },
		{ customer: "Bharat", amount: "90" },
	],
	...extra,
});

beforeEach(() => {
	Object.values(api).forEach((f) => f.mockReset());
	approvals.decideApproval.mockReset();
});

describe("RoutineRunDrawer", () => {
	it("shows each step with status, run as, model and output", () => {
		const w = mount(RoutineRunDrawer, { props: { modelValue: true, run: run("completed") } });
		const text = w.text();
		expect(text).toContain("12 invoices");
		expect(text).toContain("openai/gpt-5");
		expect(text).toContain("a@b.c");
		expect(w.findAll("[data-step]")).toHaveLength(2);
	});

	it("shows each step label, error and input summary", () => {
		const w = mount(RoutineRunDrawer, { props: { modelValue: true, run: run("failed") } });
		const s1 = w.find("[data-step='1']").text();
		const s2 = w.find("[data-step='2']").text();
		expect(s1).toContain("Read overdue invoices");
		expect(s1).toContain("Status is overdue");
		expect(s2).toContain("Tell the owner");
		expect(s2).toContain("The mail server refused the message.");
	});

	it("shows the error text of a failed run and a Retry button", async () => {
		api.retryRun.mockResolvedValue({ name: "run2", status: "queued", steps: [] });
		const w = mount(RoutineRunDrawer, {
			props: { modelValue: true, run: run("failed", { error: "The ERP refused the write." }) },
		});
		expect(w.text()).toContain("The ERP refused the write.");
		await w.find("[data-label='Retry']").trigger("click");
		await flushPromises();
		expect(api.retryRun).toHaveBeenCalledWith("run1");
		expect(w.emitted("retried")[0][0].name).toBe("run2");
	});

	it("shows no Retry on a run that did not fail", () => {
		for (const s of ["completed", "running", "queued", "stopped", "waiting_approval"]) {
			const w = mount(RoutineRunDrawer, { props: { modelValue: true, run: run(s) } });
			expect(w.find("[data-label='Retry']").exists()).toBe(false);
		}
	});

	it("shows the items to approve with Approve and Reject when the run waits and the person can act", () => {
		const w = mount(RoutineRunDrawer, {
			props: { modelValue: true, run: run("waiting_approval", { approval: gate() }) },
		});
		const text = w.find("[data-gate]").text();
		expect(text).toContain("Acme");
		expect(text).toContain("1,200");
		expect(text).toContain("Bharat");
		expect(w.find("[data-label='Approve']").exists()).toBe(true);
		expect(w.find("[data-label='Reject']").exists()).toBe(true);
	});

	it("shows the will lines above the items, and each item's fields in full", () => {
		const body = "Dear Acme,\n\nYour invoice is overdue.\nThanks";
		const w = mount(RoutineRunDrawer, {
			props: {
				modelValue: true,
				run: run("waiting_approval", {
					approval: gate({
						will: ["Will send 2 emails about Sales Invoice records."],
						items: [{ customer: "Acme", body, amount: 1200, to: ["a@b.c", "d@e.f"], paid: false }],
					}),
				}),
			},
		});
		const will = w.find("[data-gate-will]");
		const item = w.find("[data-gate-item]");
		expect(will.text()).toContain("Will send 2 emails about Sales Invoice records.");
		expect(will.element.compareDocumentPosition(item.element) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
		const fields = w.findAll("[data-gate-field]");
		expect(fields.map((f) => f.attributes("data-gate-field"))).toEqual(["customer", "body", "amount", "to", "paid"]);
		const value = (name) => w.find(`[data-gate-field='${name}'] [data-gate-value]`);
		expect(value("body").element.textContent).toBe(body);
		expect(value("body").classes()).toContain("whitespace-pre-wrap");
		expect(value("amount").text()).toBe("1200");
		expect(value("to").text()).toBe('["a@b.c","d@e.f"]');
		expect(value("paid").text()).toBe("false");
	});

	it("scrolls long text inside the dialog and never renders it as HTML", () => {
		const w = mount(RoutineRunDrawer, {
			props: {
				modelValue: true,
				run: run("waiting_approval", { approval: gate({ items: [{ body: "<b>bold</b> " + "x".repeat(900) }] }) }),
			},
		});
		const box = w.find("[data-gate-items]");
		expect(box.classes().join(" ")).toMatch(/overflow-y-auto/);
		expect(box.classes().join(" ")).toMatch(/max-h-/);
		expect(w.find("[data-gate-value] b").exists()).toBe(false);
		expect(w.find("[data-gate-value]").text()).toContain("<b>bold</b>");
	});

	it("shows no Approve or Reject when the person cannot act or the run is not waiting", () => {
		const cannot = mount(RoutineRunDrawer, {
			props: { modelValue: true, run: run("waiting_approval", { approval: gate({ can_act: 0 }) }) },
		});
		const done = mount(RoutineRunDrawer, { props: { modelValue: true, run: run("completed") } });
		for (const w of [cannot, done]) {
			expect(w.find("[data-label='Approve']").exists()).toBe(false);
			expect(w.find("[data-label='Reject']").exists()).toBe(false);
		}
	});

	it("Approve calls the approvals decide endpoint, then reloads the run", async () => {
		approvals.decideApproval.mockResolvedValue({ ok: true });
		api.getRun.mockResolvedValue(run("queued"));
		const w = mount(RoutineRunDrawer, {
			props: { modelValue: true, run: run("waiting_approval", { approval: gate() }) },
		});
		await w.find("[data-label='Approve']").trigger("click");
		await flushPromises();
		expect(approvals.decideApproval).toHaveBeenCalledWith("ar1", "Approve", 1);
		expect(api.getRun).toHaveBeenCalledWith("run1");
		expect(w.emitted("changed")[0][0].status).toBe("queued");
	});

	it("Reject calls decide with approve 0", async () => {
		approvals.decideApproval.mockResolvedValue({ ok: true });
		api.getRun.mockResolvedValue(run("stopped"));
		const w = mount(RoutineRunDrawer, {
			props: { modelValue: true, run: run("waiting_approval", { approval: gate() }) },
		});
		await w.find("[data-label='Reject']").trigger("click");
		await flushPromises();
		expect(approvals.decideApproval).toHaveBeenCalledWith("ar1", "Reject", 0);
		expect(api.getRun).toHaveBeenCalledWith("run1");
	});

	it("a refused decision shows no reload", async () => {
		approvals.decideApproval.mockRejectedValue(new Error("Not permitted"));
		const w = mount(RoutineRunDrawer, {
			props: { modelValue: true, run: run("waiting_approval", { approval: gate() }) },
		});
		await w.find("[data-label='Approve']").trigger("click");
		await flushPromises();
		expect(api.getRun).not.toHaveBeenCalled();
	});

	it("shows Stop on a queued, running or waiting run and calls stop_run", async () => {
		for (const s of ["queued", "running", "waiting_approval"]) {
			const w = mount(RoutineRunDrawer, { props: { modelValue: true, run: run(s) } });
			expect(w.find("[data-label='Stop']").exists()).toBe(true);
		}
		for (const s of ["completed", "failed", "stopped"]) {
			const w = mount(RoutineRunDrawer, { props: { modelValue: true, run: run(s) } });
			expect(w.find("[data-label='Stop']").exists()).toBe(false);
		}
		api.stopRun.mockResolvedValue(run("stopped"));
		const w = mount(RoutineRunDrawer, { props: { modelValue: true, run: run("running") } });
		await w.find("[data-label='Stop']").trigger("click");
		await flushPromises();
		expect(api.stopRun).toHaveBeenCalledWith("run1");
		expect(w.emitted("changed")[0][0].status).toBe("stopped");
	});
});
