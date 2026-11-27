import { describe, it, expect, vi, beforeEach } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";

const api = vi.hoisted(() => ({ retryRun: vi.fn() }));
vi.mock("@/api/agentsFramework", () => api);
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

beforeEach(() => api.retryRun.mockReset());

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
});
