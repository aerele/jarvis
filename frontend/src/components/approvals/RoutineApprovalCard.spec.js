import { describe, expect, it, vi, beforeEach, afterEach } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";

const api = vi.hoisted(() => ({ getApprovalCard: vi.fn(), decideRoutineCard: vi.fn() }));
const toast = vi.hoisted(() => ({ error: vi.fn(), success: vi.fn() }));
const runNow = vi.hoisted(() => vi.fn());
vi.mock("@/api/agentsFramework", () => ({ runRoutineNow: runNow }));
vi.mock("frappe-ui", async () => {
	const dayjs = (await import("dayjs")).default;
	const stubs = await import("@/test/frappeUiStubs.js");
	return { ...stubs, toast, dayjsLocal: (s) => (s ? dayjs(s) : dayjs()) };
});
vi.mock("@/api/approvals", () => api);

import RoutineApprovalCard from "./RoutineApprovalCard.vue";
import src from "./RoutineApprovalCard.vue?raw";
import { toggled, leaveOutOf } from "@/lib/routineCard";

const change = (index, over = {}) => ({
	index,
	change: `Change ${index}`,
	why: `Why ${index}`,
	fields: [],
	needs: [],
	state: "waiting",
	reason: "",
	doctype: "",
	name: "",
	...over,
});
const card = (over = {}) => ({
	request: "AR-1",
	run: "RUN-1",
	run_status: "waiting_approval",
	title: "Morning check",
	app: "GitHub",
	target: "aerele/jarvis",
	chat: "",
	status: "Pending",
	open: 1,
	busy: 0,
	changes: [change(0), change(1), change(2)],
	total: 3,
	approved: 3,
	done: 0,
	will: [],
	blocked: "",
	decided_at: "",
	answered_on: "",
	also_on: [],
	ends_at: "2099-01-02 06:00:00",
	ended: "",
	...over,
});
const mountCard = (c = card()) => mount(RoutineApprovalCard, { props: { card: c } });
const ticks = (w) => w.findAll('[data-testid="rc-tick"]');
const approve = (w) => w.find('[data-testid="rc-approve"]');

beforeEach(() => {
	api.getApprovalCard.mockReset().mockResolvedValue({ ok: true, data: null });
	api.decideRoutineCard.mockReset().mockResolvedValue({ ok: true });
	toast.error.mockReset();
	toast.success.mockReset();
	runNow.mockReset().mockResolvedValue({});
});
afterEach(() => vi.useRealTimers());

describe("tick rules", () => {
	// Break: leaving out a change another one needs would send an approval that cannot be made.
	it("unticking a change unticks what needs it, and ticking one ticks what it needs", () => {
		const cs = [change(0), change(1, { needs: [0] }), change(2, { needs: [1] }), change(3)];
		const all = new Set([0, 1, 2, 3]);
		expect([...toggled(cs, all, 0, false)]).toEqual([3]);
		expect([...toggled(cs, new Set([3]), 2, true)].sort()).toEqual([0, 1, 2, 3]);
		expect(leaveOutOf(cs, new Set([3]))).toEqual([0, 1, 2]);
	});
});

describe("RoutineApprovalCard open", () => {
	// Break: the button count stops following the ticks, or the card starts with something unticked.
	it("starts all ticked, the button counts the ticks, none ticked disables it", async () => {
		const w = mountCard();
		expect(w.text()).toContain("3 changes in GitHub");
		expect(w.text()).toContain("Waiting for you");
		expect(approve(w).text()).toBe("Approve 3 changes");
		await ticks(w)[1].setValue(false);
		await ticks(w)[2].setValue(false);
		expect(approve(w).text()).toBe("Approve 1 change");
		await ticks(w)[0].setValue(false);
		expect(approve(w).attributes("disabled")).toBeDefined();
	});

	// Break: the server gets no leave_out, so a ticked-off change is made anyway.
	it("approving sends the unticked indexes and the card is re-read", async () => {
		const w = mountCard(card({ changes: [change(0), change(1, { needs: [0] }), change(2)] }));
		api.getApprovalCard.mockResolvedValue({
			ok: true,
			data: card({ status: "Approved", open: 0, busy: 1 }),
		});
		await ticks(w)[0].setValue(false); // also unticks 1
		await approve(w).trigger("click");
		await flushPromises();
		expect(api.decideRoutineCard).toHaveBeenCalledWith("AR-1", true, [0, 1]);
		expect(w.emitted("decided")).toHaveLength(1);
		expect(w.find('[data-testid="rc-busy"]').exists()).toBe(true);
		w.unmount();
	});

	// Break: a double click answers the request twice.
	it("a second click while the answer is going out does nothing", async () => {
		let release;
		api.decideRoutineCard.mockReturnValue(new Promise((r) => (release = r)));
		const w = mountCard();
		await approve(w).trigger("click");
		await approve(w).trigger("click");
		await w.find('[data-testid="rc-reject"]').trigger("click");
		expect(api.decideRoutineCard).toHaveBeenCalledTimes(1);
		release({ ok: true });
		await flushPromises();
	});

	// Break: Reject sends leave_out or approve=1.
	it("Reject all sends a plain rejection", async () => {
		const w = mountCard();
		await w.find('[data-testid="rc-reject"]').trigger("click");
		await flushPromises();
		expect(api.decideRoutineCard).toHaveBeenCalledWith("AR-1", false, []);
	});

	// Break: a server refusal is swallowed and the card shows a stale open state.
	it("a refusal shows the plain error and reads the card again", async () => {
		api.decideRoutineCard.mockRejectedValue(new Error("Already answered"));
		const w = mountCard();
		await approve(w).trigger("click");
		await flushPromises();
		expect(toast.error).toHaveBeenCalledWith(expect.stringContaining("Already answered"));
		expect(api.getApprovalCard).toHaveBeenCalledWith({ request: "AR-1" });
		expect(w.emitted("decided")).toBeUndefined();
	});

	// Break: the Why column stays as an empty third of the table.
	it("drops the Why column when no change has a why", () => {
		const none = mountCard(
			card({ changes: [change(0, { why: "" }), change(1, { why: "" })] })
		);
		expect(none.text()).not.toContain("Why");
		expect(none.findAll("col")).toHaveLength(2);
		const some = mountCard();
		expect(some.text()).toContain("Why");
		expect(some.findAll("col").map((c) => c.attributes("style"))).toEqual([
			expect.stringContaining("6%"),
			expect.stringContaining("58.1%"),
			expect.stringContaining("35.9%"),
		]);
	});

	// Break: a long agent text is cut, or it renders as HTML.
	it("shows a long value in full as text, in its own scrolling box", () => {
		const long = "Thank you for the report. ".repeat(40) + "<img src=x onerror=alert(1)>";
		const w = mountCard(
			card({ changes: [change(0, { fields: [{ label: "Body", value: long }] })] })
		);
		const box = w.find('[data-testid="rc-long"]');
		expect(box.text()).toBe(long);
		expect(box.classes()).toContain("overflow-y-auto");
		expect(w.find("img").exists()).toBe(false);
	});

	// Break: a card that cannot be approved still lets Approve through.
	it("blocked: shows the sentence, Approve is off, Reject still works", async () => {
		const w = mountCard(card({ blocked: "Email is not set up on this site." }));
		expect(w.find('[data-testid="rc-blocked"]').text()).toBe(
			"Email is not set up on this site."
		);
		expect(approve(w).attributes("disabled")).toBeDefined();
		await approve(w).trigger("click");
		expect(api.decideRoutineCard).not.toHaveBeenCalled();
		await w.find('[data-testid="rc-reject"]').trigger("click");
		expect(api.decideRoutineCard).toHaveBeenCalledWith("AR-1", false, []);
	});
});

describe("RoutineApprovalCard states", () => {
	// Break: the card polls forever, or never.
	it("busy: no buttons, polls every 3 s, stops once done and on unmount", async () => {
		vi.useFakeTimers();
		api.getApprovalCard
			.mockResolvedValueOnce({
				ok: true,
				data: card({ status: "Approved", open: 0, busy: 1 }),
			})
			.mockResolvedValue({
				ok: true,
				data: card({
					status: "Approved",
					open: 0,
					busy: 0,
					done: 3,
					changes: [0, 1, 2].map((i) => change(i, { state: "made" })),
				}),
			});
		const w = mountCard(card({ status: "Approved", open: 0, busy: 1 }));
		expect(w.find('[data-testid="rc-busy"]').exists()).toBe(true);
		expect(approve(w).exists()).toBe(false);
		await vi.advanceTimersByTimeAsync(3000);
		await vi.advanceTimersByTimeAsync(3000);
		expect(w.text()).toContain("3 changes made");
		const calls = api.getApprovalCard.mock.calls.length;
		await vi.advanceTimersByTimeAsync(9000);
		expect(api.getApprovalCard.mock.calls.length).toBe(calls);
		w.unmount();
	});

	// Break: the poll outlives the card.
	it("busy: stops asking after the card is gone", async () => {
		vi.useFakeTimers();
		api.getApprovalCard.mockResolvedValue({
			ok: true,
			data: card({ status: "Approved", open: 0, busy: 1 }),
		});
		const w = mountCard(card({ status: "Approved", open: 0, busy: 1 }));
		await vi.advanceTimersByTimeAsync(3000);
		w.unmount();
		const calls = api.getApprovalCard.mock.calls.length;
		await vi.advanceTimersByTimeAsync(30000);
		expect(api.getApprovalCard.mock.calls.length).toBe(calls);
	});

	// Break: a failed or left-out change reads as made, or a made record loses its link.
	it("done: each change keeps its state, a failure its reason, a record its link", async () => {
		const w = mountCard(
			card({
				status: "Approved",
				open: 0,
				chat: "/jarvis/c/CONV-1",
				done: 1,
				approved: 2,
				changes: [
					change(0, { state: "made", doctype: "Sales Invoice", name: "SINV 1" }),
					change(1, { state: "failed", reason: "Issue 35 is locked." }),
					change(2, { state: "left_out" }),
				],
			})
		);
		expect(w.text()).toContain("1 of 3 changes made");
		expect(w.text()).toContain("1 failed");
		const rows = w.findAll('[data-testid="rc-result"]');
		expect(rows.map((r) => r.attributes("data-state"))).toEqual([
			"made",
			"failed",
			"left_out",
		]);
		expect(w.find('[data-testid="rc-link"]').attributes("href")).toBe(
			"/app/sales-invoice/SINV%201"
		);
		expect(w.find('[data-testid="rc-reason"]').text()).toBe("Issue 35 is locked.");
		expect(rows[2].text()).toContain("Left out");
	});

	// Break: an answer given in Telegram looks unanswered, or a rejection looks like an approval.
	it("rejected and answered in Telegram say who answered where", () => {
		const tg = mountCard(
			card({
				status: "Approved",
				open: 0,
				answered_on: "Telegram",
				decided_at: "2020-01-01 08:12:00",
			})
		);
		expect(tg.text()).toContain("You approved this in Telegram on");
		expect(tg.text()).toContain("at 8:12 AM.");
		expect(tg.text()).toContain("3 changes in GitHub");
		const no = mountCard(
			card({
				status: "Rejected",
				open: 0,
				answered_on: "Jarvis",
				decided_at: "2020-01-01 08:12:00",
			})
		);
		expect(no.text()).toContain("You rejected this on");
		expect(no.text()).toContain("Rejected");
		expect(approve(no).exists()).toBe(false);
	});

	// Break: an ended card keeps its buttons, or loses the server sentence.
	it("ended shows the server sentence and no buttons", () => {
		const w = mountCard(
			card({
				status: "Dismissed",
				open: 0,
				ended: "Nobody answered in 24 hours, so nothing changed.",
			})
		);
		expect(w.find('[data-testid="rc-ended"]').text()).toBe(
			"Nobody answered in 24 hours, so nothing changed."
		);
		expect(w.text()).toContain("Ended");
		expect(approve(w).exists()).toBe(false);
	});
});

describe("RoutineApprovalCard noun and run again", () => {
	// Break: an email card says "changes", or the button counts the wrong noun.
	it("the title and the button use the card's noun", async () => {
		const w = mountCard(
			card({
				noun: "email",
				app: "",
				changes: [change(0), change(1), change(2), change(3)],
				total: 4,
			})
		);
		expect(w.text()).toContain("4 emails");
		expect(approve(w).text()).toBe("Approve 4 emails");
		for (const i of [1, 2, 3]) await ticks(w)[i].setValue(false);
		expect(approve(w).text()).toBe("Approve 1 email");
	});

	// Break: Run again starts the wrong routine, twice, or hides a refusal.
	it("Run again starts the card's routine once and says when it fails", async () => {
		let release;
		runNow.mockReturnValue(new Promise((r) => (release = r)));
		const w = mountCard(card({ status: "Dismissed", open: 0, routine: "RT-1" }));
		const b = w.find('[data-testid="rc-run-again"]');
		await b.trigger("click");
		await b.trigger("click");
		expect(runNow).toHaveBeenCalledTimes(1);
		expect(runNow).toHaveBeenCalledWith("RT-1");
		release({});
		await flushPromises();
		expect(toast.success).toHaveBeenCalled();
		runNow.mockRejectedValue(new Error("Routine is off"));
		await b.trigger("click");
		await flushPromises();
		expect(toast.error).toHaveBeenCalledWith(expect.stringContaining("Routine is off"));
	});
});

describe("RoutineApprovalCard source", () => {
	// Break: agent text reaches the DOM as HTML.
	it("has no v-html", () => {
		expect(src).not.toMatch(/v-html|innerHTML/);
	});
});
