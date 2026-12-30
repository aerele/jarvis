import { mount, flushPromises } from "@vue/test-utils";
import { describe, it, expect, vi, beforeEach } from "vitest";

vi.mock("frappe-ui", () => ({
	Button: {
		props: ["label", "disabled", "loading"],
		emits: ["click"],
		template: '<button :disabled="disabled" @click="$emit(\'click\')">{{ label }}</button>',
	},
	FormControl: {
		props: ["modelValue", "label", "disabled"],
		emits: ["update:modelValue"],
		template:
			'<label>{{ label }}<textarea :value="modelValue" :disabled="disabled" @input="$emit(\'update:modelValue\', $event.target.value)" /></label>',
	},
	toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn() },
}));
vi.mock("@/api/approvals", () => ({ getPendingAction: vi.fn(), decideWhatsappDraft: vi.fn() }));
const push = vi.fn();
vi.mock("vue-router", () => ({ useRouter: () => ({ push }) }));
vi.mock("@/components/JvSpinner.vue", () => ({
	default: { props: ["label"], template: '<span role="status">{{ label }}</span>' },
}));

import { toast } from "frappe-ui";
import * as approvals from "@/api/approvals";
import WhatsappDraftDetail from "./WhatsappDraftDetail.vue";

const APPROVE = "Create draft and send reply";
const HOSTILE = '<img src=x onerror="window.__pwned=1">';
const rec = (over = {}) => ({
	name: "PA-9",
	kind: "whatsapp_draft",
	status: "Pending",
	summary: "Sales Invoice for ABC Traders",
	card: {
		kind: "create",
		doctype: "Sales Invoice",
		rows: [{ label: "Customer", value: "ABC-001" }],
		tables: [],
		whatsapp: {
			party: "ABC Traders",
			to: "919999900001",
			items: [{ item: HOSTILE, qty: "10 Nos", rate: "₹ 1,200.00", amount: "₹ 12,000.00" }],
			total: "₹ 12,000.00",
			reply: "Draft prepared.",
		},
	},
	conversation: "conv-1",
	conversation_title: "WhatsApp: invoice ABC",
	can_act: 1,
	reason: "",
	reply_status: "",
	...over,
});

let onDecided;
const button = (w, label) => w.findAll("button").find((b) => b.text() === label);
async function mountWith(r) {
	approvals.getPendingAction.mockResolvedValue(r);
	const w = mount(WhatsappDraftDetail, { props: { name: "PA-9", onDecided } });
	await flushPromises();
	return w;
}

describe("WhatsappDraftDetail", () => {
	beforeEach(() => {
		vi.clearAllMocks();
		onDecided = vi.fn();
	});

	it("shows the customer, items, amounts and the reply, as text", async () => {
		const w = await mountWith(rec());
		for (const text of ["ABC Traders", "10 Nos", "₹ 12,000.00", HOSTILE, "+919999900001"])
			expect(w.text()).toContain(text);
		expect(w.find("img").exists()).toBe(false);
		expect(w.find("textarea").element.value).toBe("Draft prepared.");
	});

	it("lists what the total holds besides the lines", async () => {
		const r = rec();
		r.card.whatsapp.charges = [{ label: "GST 18%", amount: "₹ 2,160.00" }];
		const w = await mountWith(r);
		expect(w.find("tfoot").text()).toContain("GST 18%");
		expect(w.find("tfoot").text()).toContain("₹ 2,160.00");
	});

	it("sends the edited reply with the approval", async () => {
		approvals.decideWhatsappDraft.mockResolvedValue({ ok: true, reply_status: "Sent" });
		const w = await mountWith(rec());
		await w.find("textarea").setValue("Done, Ravi");
		await button(w, APPROVE).trigger("click");
		await flushPromises();
		expect(approvals.decideWhatsappDraft).toHaveBeenCalledWith(
			"PA-9",
			"approve",
			"Done, Ravi"
		);
		expect(toast.success).toHaveBeenCalledWith("Draft created and reply sent.");
		expect(onDecided).toHaveBeenCalledTimes(1);
	});

	it("does not approve an empty reply, but still rejects", async () => {
		approvals.decideWhatsappDraft.mockResolvedValue({ ok: true });
		const w = await mountWith(rec());
		await w.find("textarea").setValue("  ");
		expect(button(w, APPROVE).attributes("disabled")).toBeDefined();
		await button(w, "Reject").trigger("click");
		await flushPromises();
		expect(approvals.decideWhatsappDraft.mock.calls[0][1]).toBe("reject");
		expect(onDecided).toHaveBeenCalled();
	});

	it("says when the draft was saved but the reply was not sent", async () => {
		approvals.decideWhatsappDraft.mockResolvedValue({ ok: true, reply_status: "Failed" });
		const w = await mountWith(rec());
		await button(w, APPROVE).trigger("click");
		await flushPromises();
		expect(toast.error).toHaveBeenCalledWith(
			"Draft created, but the WhatsApp reply was not sent."
		);
	});

	it.each([
		["Queued", "has not confirmed the reply yet"],
		["", "No WhatsApp reply is recorded"],
	])("does not call reply status %o a success", async (reply_status, text) => {
		approvals.decideWhatsappDraft.mockResolvedValue({ ok: true, reply_status });
		const w = await mountWith(rec());
		await button(w, APPROVE).trigger("click");
		await flushPromises();
		expect(toast.warning).toHaveBeenCalledWith(expect.stringContaining(text));
		expect(toast.success).not.toHaveBeenCalled();
	});

	it("keeps the card and the edit when the approval is refused for now", async () => {
		approvals.decideWhatsappDraft.mockResolvedValue({ ok: false, reason_code: "busy" });
		const w = await mountWith(rec());
		await w.find("textarea").setValue("My text");
		await button(w, APPROVE).trigger("click");
		await flushPromises();
		expect(w.find('[role="alert"]').text()).toContain("Try again in a moment");
		expect(w.find("textarea").element.value).toBe("My text");
		w.vm.refresh();
		await flushPromises();
		expect(w.find("textarea").element.value).toBe("My text");
		expect(onDecided).not.toHaveBeenCalled();
	});

	it("shows a settled draft read-only", async () => {
		const w = await mountWith(
			rec({ status: "Executed", can_act: 0, reply_status: "Unconfirmed" })
		);
		expect(w.find("textarea").exists()).toBe(false);
		expect(button(w, APPROVE)).toBeUndefined();
		expect(w.text()).toContain("has not confirmed the reply yet");
	});

	it("offers a retry when loading fails", async () => {
		approvals.getPendingAction.mockRejectedValueOnce(new Error("offline"));
		const w = mount(WhatsappDraftDetail, { props: { name: "PA-9", onDecided } });
		await flushPromises();
		approvals.getPendingAction.mockResolvedValue(rec());
		await button(w, "Try again").trigger("click");
		await flushPromises();
		expect(w.text()).toContain("ABC Traders");
	});
});
