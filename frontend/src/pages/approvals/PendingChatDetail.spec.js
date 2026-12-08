import { mount, flushPromises } from "@vue/test-utils";
import { describe, it, expect, vi, beforeEach } from "vitest";

vi.mock("frappe-ui", () => ({
	Badge: { props: ["label"], template: "<span>{{ label }}</span>" },
	Button: {
		props: ["label", "disabled", "loading"],
		emits: ["click"],
		template:
			'<button :disabled="disabled" :aria-label="$attrs[\'aria-label\']" @click="$emit(\'click\')">{{ label }}</button>',
	},
	toast: { success: vi.fn(), error: vi.fn() },
}));
vi.mock("@/api/approvals", () => ({ getPendingAction: vi.fn() }));
vi.mock("@/api", () => ({ confirmTool: vi.fn(), dismissTool: vi.fn() }));
const push = vi.fn();
vi.mock("vue-router", () => ({ useRouter: () => ({ push }) }));
vi.mock("@/components/JvSpinner.vue", () => ({
	default: { props: ["label"], template: '<span role="status">{{ label }}</span>' },
}));

import { toast } from "frappe-ui";
import * as approvals from "@/api/approvals";
import * as core from "@/api";
import PendingChatDetail from "./PendingChatDetail.vue";

const HOSTILE = '<img src=x onerror="window.__pwned=1">';

const rec = (over = {}) => ({
	name: "PA-9",
	kind: "chat",
	status: "Pending",
	tool: "create_doc",
	summary: "Create a ToDo",
	card: {
		kind: "create",
		doctype: "ToDo",
		name: null,
		rows: [{ label: "Description", value: "Call the bank" }],
		tables: [],
	},
	conversation: "conv-1",
	conversation_title: "Quarter close",
	origin_page: "",
	can_act: 1,
	pending_card_safe: true,
	reason_code: "",
	reason: "",
	...over,
});

let onDecided;
const button = (w, label) => w.findAll("button").find((b) => b.text() === label);

async function mountWith(r) {
	approvals.getPendingAction.mockResolvedValue(r);
	const w = mount(PendingChatDetail, {
		props: { name: "PA-9", onDecided },
		attachTo: document.body,
	});
	await flushPromises();
	return w;
}

describe("PendingChatDetail", () => {
	beforeEach(() => {
		vi.clearAllMocks();
		onDecided = vi.fn();
	});

	it("shows loading, then the chat's card with Confirm, Discard and Open chat", async () => {
		let resolve;
		approvals.getPendingAction.mockReturnValue(new Promise((r) => (resolve = r)));
		const w = mount(PendingChatDetail, { props: { name: "PA-9", onDecided } });
		expect(w.text()).toContain("Loading the proposed action");
		expect(w.attributes("aria-busy")).toBe("true");
		resolve(rec());
		await flushPromises();
		expect(w.attributes("aria-busy")).toBe("false");
		expect(w.text()).toContain("Quarter close");
		expect(w.text()).toContain("Call the bank");
		expect(button(w, "Confirm")).toBeTruthy();
		expect(button(w, "Discard")).toBeTruthy();
		expect(button(w, "Open chat").attributes("aria-label")).toBe("Open chat: Quarter close");
	});

	it("shows a load error with a retry", async () => {
		approvals.getPendingAction.mockRejectedValueOnce(new Error("no longer available"));
		const w = mount(PendingChatDetail, { props: { name: "PA-9", onDecided } });
		await flushPromises();
		expect(w.find('[role="alert"]').text()).toContain("no longer available");
		approvals.getPendingAction.mockResolvedValueOnce(rec());
		await button(w, "Try again").trigger("click");
		await flushPromises();
		expect(button(w, "Confirm")).toBeTruthy();
	});

	it("renders hostile model text as text, never HTML", async () => {
		const w = await mountWith(
			rec({
				summary: HOSTILE,
				conversation_title: HOSTILE,
				card: {
					kind: "create",
					doctype: "ToDo",
					rows: [{ label: HOSTILE, value: HOSTILE }],
					tables: [],
				},
			}),
		);
		expect(w.element.querySelectorAll("img, script").length).toBe(0);
		expect(w.text()).toContain(HOSTILE);
		expect(window.__pwned).toBeUndefined();
	});

	it("shows the card's risk banner, then its warning line, as the chat does", async () => {
		const w = await mountWith(
			rec({
				card: {
					...rec().card,
					risk: "sensitive",
					risk_line: "This sends data outside the site.",
					warning: { jobs: 3, rolled_back: false },
				},
			}),
		);
		expect(w.findAll('[role="note"]').map((n) => n.text())).toEqual([
			"This sends data outside the site.",
			"This will also start 3 background jobs.",
		]);
	});

	it("falls back to the summary when the card can't render", async () => {
		const w = await mountWith(rec({ card: "not a card" }));
		expect(w.text()).toContain("Create a ToDo");
	});

	it("does not render or act on a raw card without the safety attestation", async () => {
		const w = await mountWith(rec({ pending_card_safe: false }));
		expect(w.text()).toContain("Create a ToDo");
		expect(button(w, "Confirm")).toBeUndefined();
		expect(button(w, "Discard")).toBeUndefined();
		expect(core.confirmTool).not.toHaveBeenCalled();
	});

	it("shows a suppressed safety receipt as one Done-only terminal notice", async () => {
		const w = await mountWith(
			rec({
				pending_card_safe: false,
				can_act: 0,
				reason_code: "safety_update",
				reason: "This action was cancelled during a safety update. Nothing ran.",
			}),
		);
		expect(w.find('[role="status"]').attributes("aria-label")).toBe("Action cancelled");
		expect(w.text()).toContain(
			"This action was cancelled during a safety update. Nothing ran.",
		);
		expect(button(w, "Done")).toBeTruthy();
		for (const label of ["Confirm", "Discard", "Open chat", "Try again"]) {
			expect(button(w, label)).toBeUndefined();
		}
		expect(core.confirmTool).not.toHaveBeenCalled();
		expect(core.dismissTool).not.toHaveBeenCalled();

		await button(w, "Done").trigger("click");
		expect(onDecided).toHaveBeenCalledWith({
			ok: false,
			pa_status: "Pending",
			reason_code: "safety_update",
			outcome: "cancelled",
		});
		expect(button(w, "Done")).toBeUndefined();
	});

	for (const [label, send] of [
		["Confirm", () => core.confirmTool],
		["Discard", () => core.dismissTool],
	]) {
		it(`${label} turns a direct safety update into Done-only before it removes this row`, async () => {
			const boardRows = new Set(["PA-9", "safe-sibling"]);
			onDecided = vi.fn(() => boardRows.delete("PA-9"));
			const w = await mountWith(rec());
			send().mockResolvedValue({
				ok: false,
				reason_code: "safety_update",
				error: { message: "This direct action was cancelled. Nothing ran." },
			});

			await button(w, label).trigger("click");
			await flushPromises();

			const terminal = w.find('[role="status"]');
			expect(terminal.attributes("aria-label")).toBe("Action cancelled");
			expect(terminal.text()).toContain("This direct action was cancelled. Nothing ran.");
			expect(button(w, "Done")).toBeTruthy();
			for (const control of ["Confirm", "Discard", "Open chat", "Try again", "Retry"]) {
				expect(button(w, control)).toBeUndefined();
			}
			expect(toast.error).not.toHaveBeenCalled();
			// The board binds onDecided to this row's key. Until Done, no row is
			// removed, so a safe sibling cannot be affected by this direct result.
			expect(onDecided).not.toHaveBeenCalled();
			expect([...boardRows]).toEqual(["PA-9", "safe-sibling"]);

			await button(w, "Done").trigger("click");
			expect(onDecided).toHaveBeenCalledWith({
				ok: false,
				pa_status: "Cancelled",
				reason_code: "safety_update",
				outcome: "cancelled",
			});
			expect([...boardRows]).toEqual(["safe-sibling"]);
		});
	}

	it("confirms through the chat's confirm_tool, then says the chat continues", async () => {
		const w = await mountWith(rec());
		core.confirmTool.mockResolvedValue({ ok: true, pa_status: "Executed" });
		await button(w, "Confirm").trigger("click");
		await flushPromises();
		expect(core.confirmTool).toHaveBeenCalledWith("PA-9", "conv-1");
		expect(toast.success).toHaveBeenCalledWith("Confirmed. Jarvis continues in the chat.");
		expect(onDecided).toHaveBeenCalledTimes(1);
	});

	it("discards through the chat's dismiss_tool", async () => {
		const w = await mountWith(rec());
		core.dismissTool.mockResolvedValue({ ok: true, reason_code: "discarded" });
		await button(w, "Discard").trigger("click");
		await flushPromises();
		expect(core.dismissTool).toHaveBeenCalledWith("PA-9", "conv-1");
		expect(toast.success).toHaveBeenCalledWith("Discarded. Nothing ran.");
		expect(onDecided).toHaveBeenCalledTimes(1);
	});

	it("keeps a busy card open with the reason, and drops a decided one", async () => {
		const w = await mountWith(rec());
		core.confirmTool.mockResolvedValueOnce({
			ok: false,
			reason_code: "busy",
			error: { type: "InvalidConfirmation", message: "x" },
		});
		await button(w, "Confirm").trigger("click");
		await flushPromises();
		expect(w.find('[role="alert"]').text()).toContain("being handled right now");
		expect(onDecided).not.toHaveBeenCalled();
		core.confirmTool.mockResolvedValueOnce({
			ok: false,
			reason_code: "stale",
			pa_status: "Failed",
			error: { type: "InvalidConfirmation", message: "x" },
		});
		await button(w, "Confirm").trigger("click");
		await flushPromises();
		expect(toast.error).toHaveBeenCalledWith(
			"The record changed after this was proposed. Nothing ran.",
		);
		expect(onDecided).toHaveBeenCalledTimes(1);
	});

	it("escapes a tool's failure words before the toast", async () => {
		const w = await mountWith(rec());
		core.confirmTool.mockResolvedValue({
			ok: false,
			reason_code: "failed",
			pa_status: "Failed",
			error: { message: HOSTILE },
		});
		await button(w, "Confirm").trigger("click");
		await flushPromises();
		const [html] = toast.error.mock.calls[0];
		expect(html).not.toContain("<img");
		expect(html).toContain("&lt;img");
	});

	it("reports the outcome even after the board switched away mid-call", async () => {
		const w = await mountWith(rec());
		let resolve;
		core.confirmTool.mockReturnValue(new Promise((r) => (resolve = r)));
		await button(w, "Confirm").trigger("click");
		w.unmount();
		resolve({ ok: true, pa_status: "Executed" });
		await flushPromises();
		expect(onDecided).toHaveBeenCalledTimes(1);
	});

	it("settles a direct safety update after the board switched away", async () => {
		const w = await mountWith(rec());
		let resolve;
		core.confirmTool.mockReturnValue(new Promise((done) => (resolve = done)));
		await button(w, "Confirm").trigger("click");
		w.unmount();
		resolve({
			ok: false,
			reason_code: "safety_update",
			error: { message: "This direct action was cancelled. Nothing ran." },
		});
		await flushPromises();
		expect(onDecided).toHaveBeenCalledWith(
			expect.objectContaining({ reason_code: "safety_update" }),
		);
	});

	it("disables both decisions while one is in flight", async () => {
		const w = await mountWith(rec());
		let resolve;
		core.confirmTool.mockReturnValue(new Promise((r) => (resolve = r)));
		await button(w, "Confirm").trigger("click");
		expect(button(w, "Discard").attributes("disabled")).toBeDefined();
		await button(w, "Discard").trigger("click");
		expect(core.dismissTool).not.toHaveBeenCalled();
		resolve({ ok: true });
		await flushPromises();
	});

	it("refresh shows a card settled elsewhere, but never over a decision in flight", async () => {
		const w = await mountWith(rec());
		let resolve;
		core.confirmTool.mockReturnValue(new Promise((r) => (resolve = r)));
		await button(w, "Confirm").trigger("click");
		w.vm.refresh();
		expect(approvals.getPendingAction).toHaveBeenCalledTimes(1);
		resolve({ ok: false, reason_code: "busy" });
		await flushPromises();
		approvals.getPendingAction.mockResolvedValue(rec({ status: "Discarded", can_act: 0 }));
		w.vm.refresh();
		await flushPromises();
		expect(w.find('[role="status"]').text()).toBe("Discarded. Nothing ran.");
		expect(button(w, "Confirm")).toBeFalsy();
	});

	it("opens the conversation, or the dashboard pane it came from", async () => {
		const w = await mountWith(rec());
		await button(w, "Open chat").trigger("click");
		expect(push).toHaveBeenCalledWith("/c/conv-1");
		const d = await mountWith(rec({ origin_page: "dashboards" }));
		await button(d, "Open chat").trigger("click");
		expect(push).toHaveBeenLastCalledWith({
			name: "DashboardsPage",
			query: { conversation: "conv-1" },
		});
	});

	it("shows a closed card's status instead of the decisions", async () => {
		const w = await mountWith(rec({ status: "Executing", can_act: 0 }));
		expect(w.find('[role="status"]').text()).toBe("Running now…");
		expect(button(w, "Confirm")).toBeFalsy();
		expect(button(w, "Open chat")).toBeTruthy();
	});

	it("a failed card shows its reference (the confirmation's own id) with a copy button", async () => {
		const w = await mountWith(
			rec({
				status: "Failed",
				can_act: 0,
				reason_code: "failed",
				reason: "The action could not be applied.",
			}),
		);
		expect(w.find('[role="status"]').text()).toBe("The action could not be applied.");
		expect(w.text()).toContain("Reference:");
		expect(w.find("code").text()).toBe("PA-9");
		expect(w.find('button[aria-label="Copy reference PA-9"]').exists()).toBe(true);
	});

	it("no reference while it waits, or once it ran", async () => {
		for (const over of [
			{},
			{ status: "Executed", can_act: 0 },
			{ status: "Discarded", can_act: 0 },
		]) {
			const w = await mountWith(rec(over));
			expect(w.text()).not.toContain("Reference:");
			w.unmount();
		}
	});
});

describe("PendingChatDetail agent save card", () => {
	it("shows every app the person approves", async () => {
		const apps = {
			changed: true,
			count: 2,
			items: [
				{ key: "gh", label: "GitHub" },
				{ key: "gm", label: "Gmail" },
			],
		};
		const card = {
			kind: "agent",
			action: "create",
			agent: "",
			name: "Helper",
			current_name: "",
			shared_with: 0,
			enabled: true,
			model: "Workspace default",
			model_changed: true,
			memory: true,
			web: true,
			web_changed: true,
			apps: apps,
			avatar: { shape: "star", color: "blue", changed: false },
			tools: { changed: false, count: 0, read: [], write: [] },
			connector_actions: { changed: false, count: 0, items: [] },
			skills: { changed: false, count: 0, items: [] },
			instructions: { changed: false, text: "" },
		};
		const w = await mountWith(rec({ card }));
		expect(w.text()).toContain("GitHub");
		expect(w.text()).toContain("Gmail");
		expect(w.text()).toContain("Web search");
	});

	it("shows no apps row when apps did not change", async () => {
		const apps = { changed: false, count: 1, items: [] };
		const card = {
			kind: "agent",
			action: "create",
			agent: "",
			name: "Helper",
			current_name: "",
			shared_with: 0,
			enabled: true,
			model: "Workspace default",
			model_changed: true,
			memory: true,
			web: true,
			web_changed: true,
			apps: apps,
			avatar: { shape: "star", color: "blue", changed: false },
			tools: { changed: false, count: 0, read: [], write: [] },
			connector_actions: { changed: false, count: 0, items: [] },
			skills: { changed: false, count: 0, items: [] },
			instructions: { changed: false, text: "" },
		};
		const w = await mountWith(
			rec({
				card: { ...card, action: "update", current_name: "Helper", web_changed: false },
			}),
		);
		expect(w.text()).not.toContain("Apps");
		expect(w.text()).not.toContain("Web search");
	});
});
