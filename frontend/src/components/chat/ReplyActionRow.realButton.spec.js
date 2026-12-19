import { describe, expect, it, vi } from "vitest";
import { mount } from "@vue/test-utils";

// The frappe-ui barrel does not load under vitest, so the REAL Button and Tooltip are imported by
// path (not stubs): the bug lived inside the real Button, which sets aria-label from its own
// `label` prop after spreading $attrs, so a plain aria-label attribute was wiped.
vi.mock("frappe-ui", async () => ({
	Button: (await import("../../../node_modules/frappe-ui/src/components/Button/Button.vue"))
		.default,
	Tooltip: (await import("../../../node_modules/frappe-ui/src/components/Tooltip/Tooltip.vue"))
		.default,
}));
import ReplyActionRow from "./ReplyActionRow.vue";

describe("ReplyActionRow with the real frappe-ui Button and Tooltip", () => {
	// Break: an icon-only reply button reaches the DOM with no accessible name (aria-label dropped by Button).
	it("puts an aria-label on every <button>", () => {
		const w = mount(ReplyActionRow, {
			props: { canRead: true, canShare: true, canRetry: true },
			global: { stubs: { RouterLink: true } },
		});
		const btns = w.findAll("button.jv-rbtn");
		expect(btns.map((b) => b.attributes("data-act"))).toEqual([
			"copy",
			"read",
			"good",
			"bad",
			"share",
			"retry",
		]);
		expect(btns.map((b) => b.attributes("aria-label"))).toEqual([
			"Copy",
			"Read aloud",
			"Good reply",
			"Bad reply",
			"Share this chat",
			"Retry",
		]);
	});
});
