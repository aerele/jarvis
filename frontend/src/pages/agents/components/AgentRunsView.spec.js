import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";

const api = vi.hoisted(() => ({
	listRunView: vi.fn(),
	getRunView: vi.fn(),
	stopRun: vi.fn(),
	retryRun: vi.fn(),
	getRun: vi.fn(),
	submitRunDrafts: vi.fn(),
}));
vi.mock("@/api/agentsFramework", () => api);
vi.mock("@/api/agentPractice", () => ({ connectApp: vi.fn() }));
const sign = vi.hoisted(() => ({ signIn: vi.fn() }));
vi.mock("@/components/settings/oauthSignin", () => sign);
vi.mock("@/utils/datetime", () => ({
	toLocalMs: (d) => (d ? Date.parse(String(d).replace(" ", "T")) : null),
}));
vi.mock("frappe-ui", async () => (await import("./frappeUiStubs.js")).stubs);
vi.mock("./RoutineRunDrawer.vue", () => ({ default: { template: "<i />" } }));

import AgentRunsView from "./AgentRunsView.vue";
import { confirmCalls } from "./frappeUiStubs.js";

const NOW = new Date(2026, 11, 14, 10, 0, 0);
const at = (day, time) => `2026-12-${day} ${time}`;
const row = (name, extra = {}) => ({
	name,
	title: "Draft Purchase Invoices",
	kind: "live",
	status: "done",
	started_at: at(14, "09:00:00"),
	duration_s: 48,
	outcome: "3 drafts made",
	...extra,
});
const mountView = () => mount(AgentRunsView, { props: { agent: { name: "a1" } } });

beforeEach(() => {
	vi.useFakeTimers({ toFake: ["Date", "setInterval", "clearInterval"] });
	vi.setSystemTime(NOW);
	Object.values(api).forEach((f) => f.mockReset());
});
afterEach(() => vi.useRealTimers());

describe("AgentRunsView list", () => {
	it("groups the runs by day, newest first, with the sub line in words", async () => {
		api.listRunView.mockResolvedValue([
			row("a"),
			row("b", {
				status: "failed",
				started_at: at(13, "09:00:00"),
				outcome: "Gmail sign-in has ended",
			}),
			row("c", { started_at: at(12, "09:00:00") }),
		]);
		const w = mountView();
		await flushPromises();
		expect(w.findAll("[data-run-group] h3").map((h) => h.text())).toEqual([
			"Today",
			"Yesterday",
			"12 Dec",
		]);
		const subs = w.findAll("[data-run-sub]").map((s) => s.text());
		expect(subs[0]).toBe("9:00 am · 3 drafts made · 48 s");
		expect(subs[1]).toBe("Failed · Gmail sign-in has ended");
		expect(w.find("[data-run='b'] [data-run-sub]").classes()).toContain("text-ink-red-4");
	});

	it("marks a practice run with a grey Practice badge, never blue", async () => {
		api.listRunView.mockResolvedValue([row("p", { kind: "practice", outcome: "" })]);
		const w = mountView();
		await flushPromises();
		const badge = w.find("[data-practice-badge]");
		expect(badge.text()).toBe("Practice");
		expect(badge.attributes("data-theme")).toBe("gray");
		expect(w.find("[data-run-sub]").text()).toBe("Done · 48 s");
	});

	it("says No runs yet with no runs", async () => {
		api.listRunView.mockResolvedValue([]);
		const w = mountView();
		await flushPromises();
		expect(w.find("[data-runs-empty]").text()).toContain("No runs yet");
		expect(w.find("[data-runs-empty]").text()).toContain(
			"Each time a routine runs, or you run a practice, it shows here."
		);
	});
});

describe("AgentRunsView run", () => {
	const failed = {
		...row("f", {
			status: "failed",
			outcome: "Gmail sign-in has ended",
			started_at: at(13, "09:00:00"),
			duration_s: 3,
		}),
		reason: "It could not read your mail. Your Gmail sign-in has ended.",
		made_nothing: true,
		fix: { kind: "connect", app_connect: { app: "gmail", label: "Gmail", connector: "c1" } },
		steps: [{ state: "wrong", label: "Read supplier emails: stopped here" }],
		records: [],
		can_retry: true,
	};

	it("opens a failed run with its reason, one Connect button and Run again, and Back returns to the list", async () => {
		api.listRunView.mockResolvedValue([row("f", { status: "failed" })]);
		api.getRunView.mockResolvedValue(failed);
		const w = mountView();
		await flushPromises();
		await w.find("[data-run='f']").trigger("click");
		await flushPromises();
		expect(w.find("[data-runs-title]").text()).toBe("Draft Purchase Invoices");
		expect(w.find("[data-runs-when]").text()).toBe("Yesterday 9:00 am · 3 s");
		expect(w.find("[data-reason]").text()).toContain("Gmail sign-in has ended");
		expect(w.text()).toContain("Nothing was made or sent.");
		expect(w.find("[data-fix]").attributes("data-label")).toBe("Connect Gmail");
		expect(w.find("[data-run-again]").exists()).toBe(true);
		sign.signIn.mockResolvedValue({ status: "connected" });
		await w.find("[data-fix]").trigger("click");
		expect(sign.signIn).toHaveBeenCalledWith("c1", { label: "Gmail" });
		await w.find("[data-runs-back]").trigger("click");
		expect(w.find("[data-runs-title]").text()).toBe("Runs");
		expect(w.findAll("[data-run-row]")).toHaveLength(1);
	});

	it("Back from the list asks the panel to close the view", async () => {
		api.listRunView.mockResolvedValue([row("a")]);
		const w = mountView();
		await flushPromises();
		await w.find("[data-runs-back]").trigger("click");
		expect(w.emitted("back")).toHaveLength(1);
	});

	it("shows the records a done run made, each opening its desk page", async () => {
		api.listRunView.mockResolvedValue([row("a")]);
		api.getRunView.mockResolvedValue({
			...row("a"),
			headline: "3 draft Purchase Invoices made",
			steps: [{ state: "ok", label: "Read 3 supplier emails" }],
			records: [
				{
					doctype: "Purchase Invoice",
					name: "PI-0052",
					title: "Sharma Traders",
					amount: "₹48,260",
					status: "Draft",
					url: "/app/purchase-invoice/PI-0052",
				},
			],
		});
		const w = mountView();
		await flushPromises();
		await w.find("[data-run='a']").trigger("click");
		await flushPromises();
		expect(w.find("[data-run-status]").text()).toContain("Done");
		const rec = w.find("[data-record]");
		expect(rec.attributes("href")).toBe("/app/purchase-invoice/PI-0052");
		expect(rec.text()).toContain("PI-0052 · Sharma Traders");
		expect(rec.text()).toContain("₹48,260 · Draft");
	});

	it("lists the records it worked on and keeps the would-send email folded until Show email", async () => {
		api.listRunView.mockResolvedValue([row("a", { kind: "practice" })]);
		api.getRunView.mockResolvedValue({
			...row("a", { kind: "practice" }),
			steps: [],
			records: [],
			worked_on: [
				{ doctype: "Sales Invoice", name: "SINV-1", url: "/app/sales-invoice/SINV-1" },
			],
			would_send: { to: "a@x.com", subject: "Overdue", body: "Hello\nPlease pay." },
		});
		const w = mountView();
		await flushPromises();
		await w.find("[data-run='a']").trigger("click");
		await flushPromises();
		expect(w.find("[data-worked-record]").attributes("href")).toBe(
			"/app/sales-invoice/SINV-1"
		);
		expect(w.find("[data-email]").exists()).toBe(false);
		await w.find("[data-toggle-email]").trigger("click");
		expect(w.find("[data-email]").text()).toContain("Please pay.");
	});

	it("polls every 3 s while a run is going, and stops when the view closes", async () => {
		const running = row("r", { status: "running", outcome: "" });
		api.listRunView.mockResolvedValue([running]);
		const w = mountView();
		await flushPromises();
		api.listRunView.mockClear();
		await vi.advanceTimersByTimeAsync(3000);
		expect(api.listRunView).toHaveBeenCalledTimes(1);
		w.unmount();
		api.listRunView.mockClear();
		await vi.advanceTimersByTimeAsync(9000);
		expect(api.listRunView).not.toHaveBeenCalled();
	});

	it("does not poll when no run is going", async () => {
		api.listRunView.mockResolvedValue([row("a")]);
		mountView();
		await flushPromises();
		api.listRunView.mockClear();
		await vi.advanceTimersByTimeAsync(9000);
		expect(api.listRunView).not.toHaveBeenCalled();
	});
});

describe("AgentRunsView submit all", () => {
	const rec = (name, extra = {}) => ({
		doctype: "Purchase Invoice",
		name,
		url: `/app/purchase-invoice/${name}`,
		modified: "2026-12-14 09:00:00",
		can_submit: true,
		...extra,
	});
	const done = (extra = {}) => ({
		...row("a"),
		steps: [],
		records: [rec("PI-1"), rec("PI-2"), rec("PI-3", { can_submit: false })],
		drafts_total: "Total: 900.00 INR.",
		...extra,
	});
	const openIt = async (detail) => {
		api.listRunView.mockResolvedValue([row("a")]);
		api.getRunView.mockResolvedValue(detail);
		const w = mountView();
		await flushPromises();
		await w.find("[data-run='a']").trigger("click");
		await flushPromises();
		return w;
	};

	it("asks first, then submits only the drafts she may submit and reads the run again", async () => {
		confirmCalls.length = 0;
		api.submitRunDrafts.mockResolvedValue({ results: [], submitted: 2 });
		const w = await openIt(done());
		await w.find("[data-submit-all]").trigger("click");
		expect(api.submitRunDrafts).not.toHaveBeenCalled();
		expect(confirmCalls.at(-1).title).toBe("Submit 2 drafts?");
		expect(confirmCalls.at(-1).message).toContain("Total: 900.00 INR.");
		await confirmCalls.at(-1).onConfirm({ hideDialog: () => {} });
		expect(api.submitRunDrafts).toHaveBeenCalledWith("a", [
			{ doctype: "Purchase Invoice", name: "PI-1", modified: "2026-12-14 09:00:00" },
			{ doctype: "Purchase Invoice", name: "PI-2", modified: "2026-12-14 09:00:00" },
		]);
		expect(api.getRunView).toHaveBeenCalledTimes(2);
	});

	it("has no button on a run that is not done or has nothing she may submit", async () => {
		const w1 = await openIt(done({ status: "waiting" }));
		expect(w1.find("[data-submit-all]").exists()).toBe(false);
		const w2 = await openIt(done({ records: [rec("PI-1", { can_submit: false })] }));
		expect(w2.find("[data-submit-all]").exists()).toBe(false);
	});
});
