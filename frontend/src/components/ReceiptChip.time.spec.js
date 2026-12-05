import { describe, it, expect, vi } from "vitest";
import { mount } from "@vue/test-utils";

const dt = vi.hoisted(() => ({ formatDate: vi.fn() }));
vi.mock("@/utils/datetime", () => dt);
vi.mock("vue-router", () => ({
	useRouter: () => ({ push: vi.fn(), resolve: () => ({ href: "/" }) }),
}));
vi.mock("frappe-ui", () => ({ Button: { template: "<button><slot /></button>" } }));

import ReceiptChip from "./ReceiptChip.vue";

const row = (creation) => ({
	role: "tool",
	tool_name: "create_doc",
	tool_args: JSON.stringify({ doctype: "ToDo", doc: { description: "Call Acme" } }),
	tool_result: JSON.stringify({ ok: true, name: "TD-0001", doctype: "ToDo" }),
	action_outcome: "auto_applied",
	creation,
});

describe("ReceiptChip time", () => {
	it("reads the site-zone creation through the same helper and format as message bubbles", () => {
		dt.formatDate.mockReturnValue("5:39 PM");
		const w = mount(ReceiptChip, { props: { message: row("2026-11-29 17:39:00") } });
		expect(dt.formatDate).toHaveBeenCalledWith("2026-11-29 17:39:00", "h:mm A");
		expect(w.find(".jv-receipt-time").text()).toBe("5:39 PM");
	});

	it("shows no time without a creation", () => {
		const w = mount(ReceiptChip, { props: { message: row("") } });
		expect(w.find(".jv-receipt-time").exists()).toBe(false);
	});
});
