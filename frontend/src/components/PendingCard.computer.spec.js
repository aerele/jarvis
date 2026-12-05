import { describe, it, expect, vi } from "vitest";
import { mount } from "@vue/test-utils";

vi.mock("frappe-ui", () => ({
	Badge: { props: ["label"], template: '<span class="badge">{{ label }}</span>' },
}));

import { pendingCardOf } from "@/lib/actionSummary";
import PendingCard from "./PendingCard.vue";

// jarvis.agents.computer: the "Open the computer?" confirm card.
const CARD = {
	kind: "change",
	headline: "Open the computer?",
	doctype: "",
	count: 1,
	targets: [],
	extra: 0,
	rows: [
		{ label: "Sites it may open:", value: "example.com\n*.shop.example.org" },
		{
			label: "Files that will be copied to the computer:",
			value: "price list.xlsx\nlogo.png",
		},
	],
	text: {
		label: "Before you confirm",
		body: "Anything typed on the computer can be seen by the agent.",
	},
	sites: ["example.com", "*.shop.example.org"],
	files: ["price list.xlsx", "logo.png"],
	digest: "abc123",
};

describe("Open the computer? card", () => {
	it("passes the card gate", () => {
		expect(pendingCardOf({ preview: { card: CARD } })).toBeTruthy();
	});

	it("shows the headline, both rows, the text, and keeps each line of a row", () => {
		const w = mount(PendingCard, { props: { card: CARD } });
		expect(w.text()).toContain("Open the computer?");
		expect(w.text()).toContain("Sites it may open:");
		expect(w.text()).toContain("Files that will be copied to the computer:");
		expect(w.text()).toContain("Before you confirm");
		expect(w.text()).toContain("Anything typed on the computer");
		const rows = w.findAll(".jv-pcard-lines");
		expect(rows).toHaveLength(2);
		// the text keeps its line breaks (the style turns each into a new line)
		expect(rows[0].element.textContent).toBe("example.com\n*.shop.example.org");
		expect(rows[1].element.textContent).toBe("price list.xlsx\nlogo.png");
	});
});
