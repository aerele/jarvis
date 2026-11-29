import { describe, it, expect, vi } from "vitest";
import { mount } from "@vue/test-utils";
import ReceiptChip from "./ReceiptChip.vue";

const routerPush = vi.hoisted(() => vi.fn());
vi.mock("vue-router", () => ({
	useRouter: () => ({
		push: routerPush,
		resolve: (to) => ({ href: "/jarvis" + to }),
	}),
}));
vi.mock("frappe-ui", () => ({
	Button: {
		props: ["loading"],
		template: "<button><slot /></button>",
	},
}));

// An uncarded write with no macro or skill name: a request-scoped "confirm all"
// in a normal chat, or any covered write in an auto-mode chat (#581).
const autoApplied = {
	role: "tool",
	tool_name: "create_doc",
	tool_args: JSON.stringify({ doctype: "ToDo", doc: { description: "Call Acme" } }),
	tool_result: JSON.stringify({ ok: true, name: "TD-0001", doctype: "ToDo" }),
	action_outcome: "auto_applied",
};

describe("ReceiptChip auto-applied provenance", () => {
	it("says the user approved the request in a normal chat", () => {
		const w = mount(ReceiptChip, { props: { message: autoApplied } });
		expect(w.text()).toContain("you approved this request");
	});

	it("says the user approved the request with the bolt icon in a normal chat", () => {
		const w = mount(ReceiptChip, { props: { message: autoApplied } });
		expect(w.find(".jv-receipt-automode").exists()).toBe(false);
	});

	it("drops the confirm-all line in an auto-mode chat", () => {
		const w = mount(ReceiptChip, { props: { message: autoApplied, autoMode: true } });
		expect(w.text()).not.toContain("you approved this request");
		expect(w.find(".jv-receipt-armed").exists()).toBe(false);
	});

	it("shows the auto mode toggle's icon on an auto-mode receipt", () => {
		const w = mount(ReceiptChip, { props: { message: autoApplied, autoMode: true } });
		expect(w.find(".jv-receipt-automode").exists()).toBe(true);
	});

	it("keeps a macro's name in an auto-mode chat", () => {
		const w = mount(ReceiptChip, {
			props: { message: { ...autoApplied, armed_by_macro: "Daily close" }, autoMode: true },
		});
		expect(w.text()).toContain("Daily close");
		expect(w.find(".jv-receipt-automode").exists()).toBe(false);
	});
});

describe("ReceiptChip failure reference", () => {
	const failed = {
		role: "tool",
		tool_name: "submit_doc",
		tool_args: JSON.stringify({ doctype: "Sales Order", name: "SO-1" }),
		tool_result: JSON.stringify({
			ok: false,
			error: {
				code: "InvalidArgumentError",
				message: "Credit limit crossed",
				reference: "pa-77",
			},
		}),
		action_outcome: "failed",
	};

	it("a failed chip shows the reference with a copy button", () => {
		const w = mount(ReceiptChip, { props: { message: failed } });
		expect(w.text()).toContain("Reference:");
		expect(w.find("code").text()).toBe("pa-77");
		expect(w.find('button[aria-label="Copy reference pa-77"]').exists()).toBe(true);
	});

	it("a partial chip shows it too", () => {
		const w = mount(ReceiptChip, {
			props: { message: { ...failed, action_outcome: "partial" } },
		});
		expect(w.find("code").text()).toBe("pa-77");
	});

	it("no reference on a confirmed chip, or when the bench sent none", () => {
		expect(mount(ReceiptChip, { props: { message: autoApplied } }).text()).not.toContain(
			"Reference:"
		);
		const bare = {
			...failed,
			tool_result: JSON.stringify({ ok: false, error: { message: "x" } }),
		};
		expect(mount(ReceiptChip, { props: { message: bare } }).text()).not.toContain(
			"Reference:"
		);
	});
});

describe("ReceiptChip next step (#621)", () => {
	const created = (next) => ({
		role: "tool",
		tool_name: "create_doc",
		tool_args: JSON.stringify({ doctype: "Sales Order", values: {} }),
		tool_result: JSON.stringify({
			ok: true,
			data: {
				doctype: "Sales Order",
				name: "SO-1",
				...(next ? { suggested_next: next } : {}),
			},
		}),
		action_outcome: "confirmed",
	});
	const submit = { kind: "submit", action: null };

	it("offers the suggested step and emits it on click", async () => {
		const w = mount(ReceiptChip, { props: { message: created(submit) } });
		const btn = w.find(".jv-receipt-next button");
		expect(btn.text()).toBe("Submit");
		await btn.trigger("click");
		expect(w.emitted("next-action")[0][0]).toEqual({
			...submit,
			label: "Submit",
			doctype: "Sales Order",
			name: "SO-1",
		});
	});

	it("shows a workflow action by its label", () => {
		const wf = { kind: "workflow", action: "Approve" };
		const w = mount(ReceiptChip, { props: { message: created(wf) } });
		expect(w.find(".jv-receipt-next button").text()).toBe("Approve");
	});

	it("still words a legacy row that persisted its label", () => {
		const w = mount(ReceiptChip, {
			props: { message: created({ kind: "workflow", action: "Approve", label: "Approve" }) },
		});
		expect(w.find(".jv-receipt-next button").text()).toBe("Approve");
	});

	it("shows nothing without a suggestion", () => {
		const w = mount(ReceiptChip, { props: { message: created(null) } });
		expect(w.find(".jv-receipt-next").exists()).toBe(false);
	});

	it("hides the button once the step was acted on", () => {
		const w = mount(ReceiptChip, { props: { message: created(submit), nextDone: true } });
		expect(w.find(".jv-receipt-next").exists()).toBe(false);
	});

	it("never offers a step on a discarded create", () => {
		const m = { ...created(submit), action_outcome: "discarded" };
		const w = mount(ReceiptChip, { props: { message: m } });
		expect(w.find(".jv-receipt-next").exists()).toBe(false);
	});
});

describe("ReceiptChip draft receipt wording", () => {
	const discarded = {
		role: "tool",
		tool_name: "create_doc",
		tool_args: JSON.stringify({ doctype: "ToDo" }),
		tool_result: null,
		action_outcome: "discarded",
	};
	const failed = {
		role: "tool",
		tool_name: "update_doc",
		tool_args: JSON.stringify({ doctype: "ToDo", name: "TD-1" }),
		tool_result: JSON.stringify({ ok: false, error: { message: "It changed." } }),
		action_outcome: "failed",
	};
	// Break: a row that is not a server draft card (no prop, or the shared chat) reads differently than
	// it always has, or a draft receipt replaces more than the words (its icon, tone, why toggle).
	it("without the prop the chip is exactly what receiptView draws", () => {
		const w = mount(ReceiptChip, { props: { message: discarded } });
		expect(w.find(".jv-receipt-title").text()).toBe("Discarded, did not create a ToDo");
		const none = mount(ReceiptChip, { props: { message: discarded, draftReceipt: null } });
		expect(none.html()).toBe(w.html());
	});

	it("a draft receipt replaces the words only: tone, icon and the reason behind 'why' stay", () => {
		const plain = mount(ReceiptChip, { props: { message: failed } });
		const draft = mount(ReceiptChip, {
			props: { message: failed, draftReceipt: { text: "Not saved", tone: "error" } },
		});
		expect(draft.find(".jv-receipt-title").text()).toBe("Not saved");
		expect(plain.find(".jv-receipt-title").text()).toBe("Failed, ToDo TD-1 was not updated");
		expect(draft.classes()).toEqual(plain.classes());
		expect(draft.find(".jv-receipt-toggle").exists()).toBe(true);
		expect(draft.html().replace("Not saved", "X")).toBe(
			plain.html().replace("Failed, ToDo TD-1 was not updated", "X")
		);
	});
});

describe("ReceiptChip saved agent", () => {
	const saved = {
		role: "tool",
		tool_name: "save_agent",
		tool_args: "{}",
		tool_result: JSON.stringify({
			ok: true,
			data: {
				doctype: "Jarvis User Agent",
				name: "UA-0007",
				agent_name: "Sales bot",
				spa_route: "/agents?agent=UA-0007",
			},
		}),
		action_outcome: "confirmed",
	};

	it("links the SPA route with the agent name and never the raw id or the Desk record", () => {
		const w = mount(ReceiptChip, { props: { message: saved } });
		const a = w.find("[data-spa-link]");
		expect(a.exists()).toBe(true);
		expect(a.text()).toBe("Open Sales bot");
		expect(a.attributes("href")).toBe("/jarvis/agents?agent=UA-0007"); // with the base path
		expect(w.text()).not.toContain("UA-0007");
		expect(w.html()).not.toContain("/app/");
		a.trigger("click");
		expect(routerPush).toHaveBeenCalledWith("/agents?agent=UA-0007");
	});
});
