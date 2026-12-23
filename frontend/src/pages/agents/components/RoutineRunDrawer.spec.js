import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";

const api = vi.hoisted(() => ({
	retryRun: vi.fn(),
	stopRun: vi.fn(),
	getRun: vi.fn(),
	submitRunDrafts: vi.fn(),
	markTry: vi.fn(),
	setRoutineEnabled: vi.fn(),
	getTryDetail: vi.fn(),
	tryRoutine: vi.fn(),
}));
const approvals = vi.hoisted(() => ({ decideApproval: vi.fn() }));
vi.mock("@/api/agentsFramework", () => api);
vi.mock("@/api", () => approvals);
vi.mock("frappe-ui", async () => (await import("./frappeUiStubs.js")).stubs);

import { confirmCalls } from "./frappeUiStubs.js";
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
		{
			step_no: 1,
			step: "query",
			status: "ok",
			model_used: "openai/gpt-5",
			run_as: "a@b.c",
			duration_ms: 1200,
			output_summary: "12 invoices",
			label: "Read overdue invoices",
			error: null,
			input_summary: "Status is overdue",
		},
		{
			step_no: 2,
			step: "notify",
			status: "error",
			model_used: "",
			run_as: "a@b.c",
			duration_ms: 30,
			output_summary: "",
			label: "Tell the owner",
			error: "The mail server refused the message.",
			input_summary: "",
		},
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

describe("RoutineRunDrawer, a run waiting for an agent", () => {
	it("says who it waits for, links the agent's chat and can be stopped", () => {
		// the break: a run in waiting_agent that looks stuck, with no way to stop it
		const wait = {
			agent: "Buyer",
			note: "Waiting for Buyer",
			deadline: "",
			chat: "/jarvis/c/abc",
		};
		const w = mount(RoutineRunDrawer, {
			props: { modelValue: true, run: run("waiting_agent", { agent_wait: wait }) },
		});
		expect(w.find("[data-agent-wait]").text()).toContain("Waiting for Buyer.");
		expect(w.find("[data-agent-wait] a").attributes("href")).toBe("/jarvis/c/abc");
		expect(w.text()).toContain("Waiting for an agent");
		expect(w.text()).toContain("Stop");
	});

	it("shows Waiting for your approval while a card of the task waits", () => {
		const wait = { agent: "Buyer", note: "Waiting for your approval: shop.example", chat: "" };
		const w = mount(RoutineRunDrawer, {
			props: { modelValue: true, run: run("waiting_agent", { agent_wait: wait }) },
		});
		expect(w.find("[data-agent-wait]").text()).toContain(
			"Waiting for your approval: shop.example"
		);
		expect(w.find("[data-agent-wait] a").exists()).toBe(false);
	});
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
			props: {
				modelValue: true,
				run: run("failed", { error: "The ERP refused the write." }),
			},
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

	it("the waiting card says what it waits on and since when", () => {
		const w = mount(RoutineRunDrawer, {
			props: {
				modelValue: true,
				run: run("waiting_approval", {
					approval: gate({ total: 3, since: "2026-11-27 09:00:00" }),
				}),
			},
		});
		expect(w.find("[data-gate-waiting]").text()).toBe(
			"Waiting for your OK on 3 changes. Asked 5 minutes ago."
		);
		const one = mount(RoutineRunDrawer, {
			props: {
				modelValue: true,
				run: run("waiting_approval", { approval: gate({ total: 1 }) }),
			},
		});
		expect(one.find("[data-gate-waiting]").text()).toBe("Waiting for your OK on 1 change.");
	});

	it("the approval shows the same outcome table, so a chain reads per item", () => {
		const base = {
			record: "Customer",
			name: "new",
			action: "Create",
			outcome: "Would do",
			status: "would_do",
			reason: "",
			uses: "",
		};
		const outcome = {
			total: 2,
			rows: [
				{ ...base, step: 3, item: 1 },
				{
					...base,
					step: 4,
					item: 1,
					record: "Sales Order",
					uses: "Uses the Customer made in step 3.",
				},
			],
		};
		const waiting = (o) => ({
			props: {
				modelValue: true,
				run: run("waiting_approval", { approval: gate({ outcome: o }) }),
			},
		});
		const text = mount(RoutineRunDrawer, waiting(outcome)).find("[data-gate-outcome]").text();
		expect(text).toContain("Sales Order");
		expect(text).toContain("Uses the Customer made in step 3.");
		const none = mount(RoutineRunDrawer, waiting(null));
		expect(none.find("[data-gate-outcome]").exists()).toBe(false);
	});

	it("shows the will lines above the items, and each item's fields in full", () => {
		const body = "Dear Acme,\n\nYour invoice is overdue.\nThanks";
		const w = mount(RoutineRunDrawer, {
			props: {
				modelValue: true,
				run: run("waiting_approval", {
					approval: gate({
						will: ["Will send 2 emails about Sales Invoice records."],
						items: [
							{
								customer: "Acme",
								body,
								amount: 1200,
								to: ["a@b.c", "d@e.f"],
								paid: false,
							},
						],
					}),
				}),
			},
		});
		const will = w.find("[data-gate-will]");
		const item = w.find("[data-gate-item]");
		expect(will.text()).toContain("Will send 2 emails about Sales Invoice records.");
		expect(
			will.element.compareDocumentPosition(item.element) & Node.DOCUMENT_POSITION_FOLLOWING
		).toBeTruthy();
		const fields = w.findAll("[data-gate-field]");
		expect(fields.map((f) => f.attributes("data-gate-field"))).toEqual([
			"customer",
			"body",
			"amount",
			"to",
			"paid",
		]);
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
				run: run("waiting_approval", {
					approval: gate({ items: [{ body: "<b>bold</b> " + "x".repeat(900) }] }),
				}),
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
			props: {
				modelValue: true,
				run: run("waiting_approval", { approval: gate({ can_act: 0 }) }),
			},
		});
		const done = mount(RoutineRunDrawer, {
			props: { modelValue: true, run: run("completed") },
		});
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
		expect(w.emitted("update:modelValue")[0]).toEqual([false]);
	});

	it("shows the DocType labels for the items to approve, a readable key without one", async () => {
		const approval = gate();
		approval.items = [{ item_code: "A-1", actual_qty: 3 }];
		approval.labels = { item_code: "Item Code" };
		const w = mount(RoutineRunDrawer, {
			props: { modelValue: true, run: run("waiting_approval", { approval }) },
		});
		const fields = w.findAll("[data-gate-field]");
		expect(fields[0].text()).toContain("Item Code");
		expect(fields[0].text()).not.toContain("item_code");
		expect(fields[1].text()).toContain("Actual qty");
		expect(fields[1].attributes("data-gate-field")).toBe("actual_qty");
	});

	it("a poll that was in flight when Stop was pressed cannot undo the stopped run", async () => {
		vi.useFakeTimers();
		try {
			let answerPoll;
			api.getRun.mockReturnValue(new Promise((r) => (answerPoll = r)));
			api.stopRun.mockResolvedValue(run("stopped"));
			const w = mount(RoutineRunDrawer, {
				props: { modelValue: true, run: run("running") },
			});
			await vi.advanceTimersByTimeAsync(3000); // a poll is now waiting for its answer
			await w.find("[data-label='Stop']").trigger("click");
			await flushPromises();
			answerPoll(run("running")); // the stale answer arrives after the stop
			await flushPromises();
			const seen = w.emitted("changed").map((c) => c[0].status);
			expect(seen).toEqual(["stopped"]);
		} finally {
			vi.useRealTimers();
		}
	});

	describe("polling", () => {
		beforeEach(() => vi.useFakeTimers());
		afterEach(() => vi.useRealTimers());

		it("asks for the run every 3 seconds while it is queued and reports each answer", async () => {
			api.getRun.mockResolvedValue(run("waiting_approval", { approval: gate() }));
			const w = mount(RoutineRunDrawer, { props: { modelValue: true, run: run("queued") } });
			expect(api.getRun).not.toHaveBeenCalled();
			await vi.advanceTimersByTimeAsync(3000);
			expect(api.getRun).toHaveBeenCalledWith("run1");
			expect(w.emitted("changed")[0][0].status).toBe("waiting_approval");
			await vi.advanceTimersByTimeAsync(6000);
			expect(api.getRun).toHaveBeenCalledTimes(3);
			w.unmount();
		});

		it("keeps asking while running and while waiting for approval", async () => {
			api.getRun.mockResolvedValue(run("running"));
			for (const s of ["running", "waiting_approval"]) {
				api.getRun.mockClear();
				const w = mount(RoutineRunDrawer, { props: { modelValue: true, run: run(s) } });
				await vi.advanceTimersByTimeAsync(3000);
				expect(api.getRun).toHaveBeenCalledTimes(1);
				w.unmount();
			}
		});

		it("does not ask for a finished run, a closed dialog or an unmounted one", async () => {
			api.getRun.mockResolvedValue(run("running"));
			for (const s of ["completed", "failed", "stopped"]) {
				const w = mount(RoutineRunDrawer, { props: { modelValue: true, run: run(s) } });
				await vi.advanceTimersByTimeAsync(10000);
				w.unmount();
			}
			const closed = mount(RoutineRunDrawer, {
				props: { modelValue: false, run: run("queued") },
			});
			await vi.advanceTimersByTimeAsync(10000);
			closed.unmount();
			expect(api.getRun).not.toHaveBeenCalled();
			const w = mount(RoutineRunDrawer, { props: { modelValue: true, run: run("queued") } });
			w.unmount();
			await vi.advanceTimersByTimeAsync(10000);
			expect(api.getRun).not.toHaveBeenCalled();
		});

		it("stops when the dialog closes and when the status turns final", async () => {
			api.getRun.mockResolvedValue(run("running"));
			const w = mount(RoutineRunDrawer, { props: { modelValue: true, run: run("queued") } });
			await vi.advanceTimersByTimeAsync(3000);
			expect(api.getRun).toHaveBeenCalledTimes(1);
			await w.setProps({ modelValue: false });
			await vi.advanceTimersByTimeAsync(9000);
			expect(api.getRun).toHaveBeenCalledTimes(1);
			await w.setProps({ modelValue: true });
			await vi.advanceTimersByTimeAsync(3000);
			expect(api.getRun).toHaveBeenCalledTimes(2);
			await w.setProps({ run: run("completed") });
			await vi.advanceTimersByTimeAsync(9000);
			expect(api.getRun).toHaveBeenCalledTimes(2);
			w.unmount();
		});

		it("after Approve it reloads at once and keeps polling until the run is final", async () => {
			approvals.decideApproval.mockResolvedValue({ ok: true });
			api.getRun.mockResolvedValue(run("running"));
			const w = mount(RoutineRunDrawer, {
				props: { modelValue: true, run: run("waiting_approval", { approval: gate() }) },
			});
			await w.find("[data-label='Approve']").trigger("click");
			await flushPromises();
			expect(api.getRun).toHaveBeenCalledTimes(1);
			await w.setProps({ run: run("running") });
			api.getRun.mockResolvedValue(run("completed"));
			await vi.advanceTimersByTimeAsync(3000);
			expect(api.getRun).toHaveBeenCalledTimes(2);
			expect(w.emitted("changed").at(-1)[0].status).toBe("completed");
			await w.setProps({ run: run("completed") });
			await vi.advanceTimersByTimeAsync(9000);
			expect(api.getRun).toHaveBeenCalledTimes(2);
			w.unmount();
		});

		it("a failed poll does not break the next one", async () => {
			api.getRun
				.mockRejectedValueOnce(new Error("offline"))
				.mockResolvedValue(run("running"));
			const w = mount(RoutineRunDrawer, { props: { modelValue: true, run: run("queued") } });
			await vi.advanceTimersByTimeAsync(6000);
			expect(api.getRun).toHaveBeenCalledTimes(2);
			expect(w.emitted("changed")).toHaveLength(1);
			w.unmount();
		});
	});
});

describe("RoutineRunDrawer test runs and exceptions", () => {
	const open = async (r) => {
		const w = mount(RoutineRunDrawer, { props: { modelValue: true, run: r } });
		await flushPromises();
		return w;
	};

	it("marks a try with a Try it badge", async () => {
		const w = await open(run("completed", { trigger: "dry_run" }));
		expect(w.find("[data-test-badge]").text()).toBe("Try it");
		expect((await open(run("completed"))).find("[data-test-badge]").exists()).toBe(false);
	});

	it("lists every exception message, a readback one too", async () => {
		const w = await open(
			run("completed", {
				exceptions: [
					{ step_no: 2, code: "readback", errors: ["The saved record differs."] },
					{ step_no: 3, code: "changed", errors: ["Changed since approval."] },
				],
			})
		);
		const text = w.find("[data-exceptions]").text();
		expect(text).toContain("The saved record differs.");
		expect(text).toContain("Changed since approval.");
		expect((await open(run("completed"))).find("[data-exceptions]").exists()).toBe(false);
	});

	describe("a test run (Try it)", () => {
		const test = (extra = {}) => ({
			finished: 1,
			sentence: "This was a test. Nothing was changed.",
			will: ["Create 2 ToDo"],
			changes: [{ description: "Call Acme" }],
			changes_total: 1,
			labels: { description: "Description" },
			notes: ["One was refused."],
			notices: ["Done, 2 drafts."],
			...extra,
		});
		const open = (r) => mount(RoutineRunDrawer, { props: { modelValue: true, run: r } });

		it("a finished test run shows the sentence, will lines, changes, notes and notices", () => {
			const w = open(run("completed", { trigger: "dry_run", test: test() }));
			expect(w.find("[data-test-sentence]").text()).toContain("Nothing was changed");
			expect(w.find("[data-test-will]").text()).toContain("Create 2 ToDo");
			expect(w.find("[data-test-changes]").text()).toContain("Call Acme");
			expect(w.find("[data-test-changes]").text()).toContain("Description");
			expect(w.find("[data-test-cut]").exists()).toBe(false);
			expect(w.find("[data-test-notes]").text()).toContain("One was refused.");
			expect(w.find("[data-test-notices]").text()).toContain("Done, 2 drafts.");
			// the text block is the message, so its header says so; "Would notify: <who>" is the step line
			expect(w.text()).toContain("Would send");
			expect(w.text()).not.toMatch(/Would notify(?!:)/);
		});

		it("a finished test run shows the outcome table, one row per item with its reason", () => {
			const rows = [
				{
					step: 3,
					item: 1,
					record: "Customer",
					name: "new",
					action: "Create",
					outcome: "Would do",
					status: "would_do",
					reason: "",
					uses: "",
				},
				{
					step: 4,
					item: 1,
					record: "Sales Order",
					name: "new",
					action: "Create",
					outcome: "Would do",
					status: "would_do",
					reason: "",
					uses: "Uses the Customer made in step 3.",
				},
				{
					step: 4,
					item: 2,
					record: "Sales Order",
					name: "new",
					action: "Skip",
					outcome: "Refused",
					status: "refused",
					reason: "The model gave X instead of Y.",
					uses: "",
				},
			];
			const w = open(
				run("completed", {
					trigger: "dry_run",
					test: test({ outcome: { rows, total: 3 } }),
				})
			);
			const table = w.find("[data-test-outcome]");
			expect(table.exists()).toBe(true);
			expect(table.text()).toContain("Customer");
			expect(table.text()).toContain("Uses the Customer made in step 3.");
			expect(table.text()).toContain("The model gave X instead of Y.");
			const badges = table.findAll(".badge");
			expect(badges.map((b) => b.text())).toEqual(["Would do", "Would do", "Refused"]);
			expect(badges.map((b) => b.attributes("data-theme"))).toEqual([
				"green",
				"green",
				"red",
			]);
		});

		it("an older test run, or one with nothing planned, has no outcome table", () => {
			const none = open(run("completed", { trigger: "dry_run", test: test() }));
			expect(none.find("[data-test-outcome]").exists()).toBe(false);
			const empty = open(
				run("completed", {
					trigger: "dry_run",
					test: test({ outcome: { rows: [], total: 0 } }),
				})
			);
			expect(empty.find("[data-test-outcome]").exists()).toBe(false);
		});

		it("shows what starts it for real as one plain line, not red", () => {
			const words = "For real, a call to its web address starts it.";
			const w = open(
				run("completed", {
					trigger: "dry_run",
					test: test({ start: "webhook", start_words: words }),
				})
			);
			const line = w.find("[data-test-start]");
			expect(line.text()).toBe(words);
			expect(line.classes().join(" ")).not.toContain("red");
			const none = open(
				run("completed", { trigger: "dry_run", test: test({ start_words: "" }) })
			);
			expect(none.find("[data-test-start]").exists()).toBe(false);
		});

		it("says how many are shown when the changes are cut", () => {
			const w = open(
				run("completed", { trigger: "dry_run", test: test({ changes_total: 80 }) })
			);
			expect(w.find("[data-test-cut]").text()).toBe("Showing 1 of 80");
		});

		it("shows nothing extra for a real run or a test run still going", () => {
			expect(
				open(run("completed", { test: null }))
					.find("[data-test-result]")
					.exists()
			).toBe(false);
			const going = open(
				run("running", { trigger: "dry_run", test: test({ finished: 0 }) })
			);
			expect(going.find("[data-test-result]").exists()).toBe(false);
		});

		it("does not show the test note in red, even when an older run stored it as an error", () => {
			const note = "This was a test. Nothing was changed.";
			const w = open(
				run("completed", {
					trigger: "dry_run",
					error: note,
					test: test({ sentence: note }),
				})
			);
			expect(w.find("[data-test-sentence]").text()).toBe(note);
			expect(w.find(".bg-surface-red-1").exists()).toBe(false);
			// a test that failed still shows its error
			const failed = open(run("failed", { trigger: "dry_run", error: "The ERP refused." }));
			expect(failed.text()).toContain("The ERP refused.");
		});
	});

	describe("how a run started", () => {
		const open = (r) => mount(RoutineRunDrawer, { props: { modelValue: true, run: r } });
		it("shows plain words, never the raw kind", () => {
			const cases = {
				manual: "Run by hand",
				schedule: "On a schedule",
				document_event: "When a record changed",
				state_reached: "When a record reached a state",
				app_event: "When a connected app sent something",
				webhook: "When its web address was called",
				brand_new: "Started another way",
			};
			for (const [kind, words] of Object.entries(cases)) {
				const w = open(run("completed", { trigger: kind }));
				expect(w.find("[data-run-start]").text()).toBe(words);
			}
		});
	});

	describe("drafts made by a run", () => {
		const open = (r) => mount(RoutineRunDrawer, { props: { modelValue: true, run: r } });
		const draft = (name, extra = {}) => ({
			doctype: "Sales Invoice",
			name,
			url: `/app/sales-invoice/${name}`,
			modified: "2026-12-07 10:00:00.000000",
			...extra,
		});
		const withDrafts = (drafts, extra = {}) => run("completed", { drafts, ...extra });

		beforeEach(() => {
			confirmCalls.length = 0;
		});

		it("lists each draft with Open, which opens the record, and Submit", () => {
			const w = open(withDrafts([draft("SINV-1")]));
			expect(w.find("[data-drafts]").text()).toContain("Drafts to review");
			expect(w.find("[data-draft-name]").text()).toBe("Sales Invoice SINV-1");
			expect(w.find("[data-draft-open]").attributes("link")).toBe(
				"/app/sales-invoice/SINV-1"
			);
			expect(w.find("[data-draft-submit]").exists()).toBe(true);
		});

		it("shows no list when the run made no drafts", () => {
			expect(
				open(run("completed", { drafts: [] }))
					.find("[data-drafts]")
					.exists()
			).toBe(false);
			expect(open(run("completed")).find("[data-drafts]").exists()).toBe(false);
		});

		it("Submit sends that one draft with the time the run showed, then shows the run again", async () => {
			const fresh = withDrafts([]);
			api.submitRunDrafts.mockResolvedValue({
				results: [
					{
						doctype: "Sales Invoice",
						name: "SINV-1",
						ok: true,
						message: "Submitted Sales Invoice SINV-1.",
					},
				],
				submitted: 1,
				run: fresh,
			});
			const w = open(withDrafts([draft("SINV-1"), draft("SINV-2")]));
			await w.findAll("[data-draft-submit]")[0].trigger("click");
			expect(api.submitRunDrafts).not.toHaveBeenCalled();
			await confirmCalls.at(-1).onConfirm({ hideDialog: () => {} });
			await flushPromises();
			expect(api.submitRunDrafts).toHaveBeenCalledWith("run1", [
				{
					doctype: "Sales Invoice",
					name: "SINV-1",
					modified: "2026-12-07 10:00:00.000000",
				},
			]);
			expect(w.emitted("changed")[0][0]).toBe(fresh);
			expect(w.find("[data-draft-results]").text()).toContain(
				"Submitted Sales Invoice SINV-1."
			);
		});

		it("says why a draft was not submitted", async () => {
			api.submitRunDrafts.mockResolvedValue({
				results: [
					{
						doctype: "Sales Invoice",
						name: "SINV-1",
						ok: false,
						message:
							"Sales Invoice SINV-1 was changed after you saw it. Open it, check it and submit it there.",
					},
				],
				submitted: 0,
				run: withDrafts([draft("SINV-1")]),
			});
			const w = open(withDrafts([draft("SINV-1")]));
			await w.find("[data-draft-submit]").trigger("click");
			await confirmCalls.at(-1).onConfirm({ hideDialog: () => {} });
			await flushPromises();
			expect(w.find("[data-draft-results]").text()).toContain(
				"was changed after you saw it"
			);
		});

		it("Submit all is only offered for two drafts or more, and asks once with the total", async () => {
			expect(
				open(withDrafts([draft("SINV-1")]))
					.find("[data-draft-submit-all]")
					.exists()
			).toBe(false);
			const list = [draft("SINV-1"), draft("SINV-2")];
			const w = open(withDrafts(list, { drafts_total: "Total: 4,500.00 INR." }));
			await w.find("[data-draft-submit-all]").trigger("click");
			expect(api.submitRunDrafts).not.toHaveBeenCalled();
			const ask = confirmCalls.at(-1);
			expect(ask.title).toBe("Submit 2 drafts?");
			expect(ask.message).toContain("Total: 4,500.00 INR.");
			api.submitRunDrafts.mockResolvedValue({
				results: [],
				submitted: 0,
				run: withDrafts([]),
			});
			await ask.onConfirm({ hideDialog: () => {} });
			expect(api.submitRunDrafts).toHaveBeenCalledTimes(1);
			expect(api.submitRunDrafts.mock.calls[0][1].map((i) => i.name)).toEqual([
				"SINV-1",
				"SINV-2",
			]);
		});

		it("one Submit asks once and shows the amount the draft carries", async () => {
			const priced = draft("SINV-1", { priced: true, total: 4500, currency: "INR" });
			const w = open(withDrafts([priced]));
			await w.find("[data-draft-submit]").trigger("click");
			const ask = confirmCalls.at(-1);
			expect(ask.title).toBe("Submit Sales Invoice SINV-1?");
			expect(ask.message).toContain("Amount: 4,500.00 INR.");
			expect(api.submitRunDrafts).not.toHaveBeenCalled();
		});

		it("says when the amount is not known, and shows none for a record with no money", async () => {
			const unknown = draft("SINV-1", { priced: true, total: null, currency: null });
			const w = open(withDrafts([unknown]));
			await w.find("[data-draft-submit]").trigger("click");
			expect(confirmCalls.at(-1).message).toContain("Amount: not known.");
			const plain = open(withDrafts([draft("SINV-2")]));
			await plain.find("[data-draft-submit]").trigger("click");
			expect(confirmCalls.at(-1).message).toBe("You submit this yourself.");
		});

		it("a workflow draft has Open only, and Submit all leaves it out", async () => {
			const flow = draft("SINV-9", { can_submit: false, workflow: true });
			const w = open(withDrafts([draft("SINV-1"), flow]));
			expect(w.findAll("[data-draft-submit]").length).toBe(1);
			expect(w.findAll("[data-draft-open]").length).toBe(2);
			expect(w.find("[data-draft-workflow]").text()).toBe("Needs approval");
			expect(w.find("[data-draft-submit-all]").exists()).toBe(false);
			const three = open(withDrafts([draft("SINV-1"), draft("SINV-2"), flow]));
			await three.find("[data-draft-submit-all]").trigger("click");
			expect(confirmCalls.at(-1).title).toBe("Submit 2 drafts?");
			api.submitRunDrafts.mockResolvedValue({
				results: [],
				submitted: 0,
				run: withDrafts([]),
			});
			await confirmCalls.at(-1).onConfirm({ hideDialog: () => {} });
			expect(api.submitRunDrafts.mock.calls[0][1].map((i) => i.name)).toEqual([
				"SINV-1",
				"SINV-2",
			]);
		});

		it("a refused call shows an error and keeps the list", async () => {
			api.submitRunDrafts.mockRejectedValue(new Error("Too many"));
			const w = open(withDrafts([draft("SINV-1")]));
			await w.find("[data-draft-submit]").trigger("click");
			await confirmCalls.at(-1).onConfirm({ hideDialog: () => {} });
			await flushPromises();
			expect(w.emitted("changed")).toBeUndefined();
			expect(w.find("[data-draft-submit]").exists()).toBe(true);
		});
	});
});

describe("RoutineRunDrawer: Right or Wrong for a try", () => {
	const finished = (extra = {}) =>
		run("completed", {
			trigger: "dry_run",
			test: {
				finished: 1,
				changes: [{ description: "Call Acme" }],
				changes_total: 1,
				...extra,
			},
		});
	const open = async (r) => {
		const w = mount(RoutineRunDrawer, { props: { modelValue: true, run: r } });
		await flushPromises();
		return w;
	};
	beforeEach(() => {
		api.markTry.mockReset();
		api.setRoutineEnabled.mockReset();
		api.getTryDetail.mockResolvedValue({
			agent: "ag1",
			compare: [],
			yours_ref: "",
			would_send: null,
		});
	});

	it("before Right it shows the record next to hers and the whole mail it would send", async () => {
		// the break: Right unlocks changes with no asking, so the person must see them first
		const body = "Please pay SINV-1.\n" + "Thank you. ".repeat(40);
		api.getTryDetail.mockResolvedValue({
			agent: "ag1",
			compare: [
				{ label: "Customer", value: "Acme", yours: "Acme", differs: false },
				{ label: "Amount", value: "1,200", yours: "900", differs: true },
			],
			yours_ref: "SINV-9",
			would_send: { to: "a@b.com", subject: "Overdue", body },
		});
		const w = await open(finished());
		expect(api.getTryDetail).toHaveBeenCalledWith("r1", "run1");
		const rows = w.findAll("[data-compare] tbody tr");
		expect(rows.map((r) => r.findAll("td").map((d) => d.text()))).toEqual([
			["Customer", "Acme", "Acme"],
			["Amount", "1,200", "900 differs"],
		]);
		expect(w.find("[data-compare]").text()).toContain("SINV-9");
		expect(w.find("[data-would-send]").text()).toContain("Would send to a@b.com: Overdue");
		expect(w.find("[data-would-send-body]").element.textContent.trim()).toBe(body.trim());
	});

	it("Wrong offers Change rules and Run again; Run again starts a new try in its place", async () => {
		api.markTry.mockResolvedValue({ name: "r1", enabled: 0 });
		api.tryRoutine.mockResolvedValue({ name: "run2", routine: "r1", status: "queued" });
		const w = mount(RoutineRunDrawer, {
			props: { modelValue: true, run: finished(), canChangeRules: true },
		});
		await flushPromises();
		await w.find("[data-mark-wrong]").trigger("click");
		await flushPromises();
		await w.find("[data-run-again]").trigger("click");
		await flushPromises();
		expect(api.tryRoutine).toHaveBeenCalledWith("r1");
		expect(w.emitted("changed").at(-1)).toEqual([
			{ name: "run2", routine: "r1", status: "queued" },
		]);
		await w.find("[data-change-rules]").trigger("click");
		expect(w.emitted("change-rules")).toEqual([[]]);
		expect(w.emitted("update:modelValue")).toEqual([[false]]);
	});

	it("keeps Right shut until what it would do is shown, and offers to load it again", async () => {
		api.getTryDetail.mockRejectedValueOnce(new Error("timeout"));
		const w = await open(finished());
		expect(w.find("[data-mark-right]").attributes("disabled")).toBeDefined();
		expect(w.find("[data-try-detail-failed]").exists()).toBe(true);
		await w.find("[data-try-detail-retry]").trigger("click");
		await flushPromises();
		expect(w.find("[data-try-detail-failed]").exists()).toBe(false);
		expect(w.find("[data-mark-right]").attributes("disabled")).toBeUndefined();
	});

	it("after Right it asks to switch on, and Switch on calls the switch and closes", async () => {
		api.markTry.mockResolvedValue({ name: "r1", enabled: 0 });
		api.setRoutineEnabled.mockResolvedValue({ name: "r1", enabled: 1, practice: null });
		const w = await open(finished());
		await w.find("[data-mark-right]").trigger("click");
		await flushPromises();
		expect(api.markTry).toHaveBeenCalledWith("r1", "run1", "right");
		expect(w.find("[data-try-ask-on]").text()).toBe("It is right. Switch it on?");
		expect(w.find("[data-try-keep-off]").text()).toBe("Keep it off");
		await w.find("[data-try-switch-on]").trigger("click");
		await flushPromises();
		expect(api.setRoutineEnabled).toHaveBeenCalledWith("r1", true);
		expect(w.emitted("update:modelValue")).toEqual([[false]]);
	});

	it("Keep it off closes and switches nothing; Wrong keeps it off and says what to do", async () => {
		api.markTry.mockResolvedValue({ name: "r1", enabled: 0 });
		const w = await open(finished());
		await w.find("[data-mark-right]").trigger("click");
		await flushPromises();
		await w.find("[data-try-keep-off]").trigger("click");
		expect(api.setRoutineEnabled).not.toHaveBeenCalled();
		expect(w.emitted("update:modelValue")).toEqual([[false]]);
		const wrong = await open(finished());
		await wrong.find("[data-mark-wrong]").trigger("click");
		await flushPromises();
		expect(api.markTry).toHaveBeenLastCalledWith("r1", "run1", "wrong");
		expect(wrong.find("[data-try-wrong]").text()).toContain("try it again");
		expect(wrong.find("[data-try-switch-on]").exists()).toBe(false);
	});

	it("says plainly when the try found nothing to act on, and offers no verdict for a real run", async () => {
		const empty = await open(
			finished({ will: ["Create ToDo"], changes: [], changes_total: 0, notices: [] })
		);
		const readOnly = await open(finished({ will: [], changes: [], changes_total: 0 }));
		expect(readOnly.find("[data-try-empty]").exists()).toBe(false);
		expect(empty.find("[data-try-empty]").text()).toContain("found nothing to act on");
		expect((await open(finished())).find("[data-try-empty]").exists()).toBe(false);
		expect((await open(run("completed"))).find("[data-try-verdict]").exists()).toBe(false);
		const failed = run("failed", { trigger: "dry_run", test: { finished: 1 } });
		expect((await open(failed)).find("[data-try-verdict]").exists()).toBe(false);
	});
});
