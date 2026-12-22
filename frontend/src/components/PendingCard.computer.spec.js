import { describe, it, expect, vi } from "vitest";
import { mount } from "@vue/test-utils";

vi.mock("frappe-ui", () => ({
	Badge: { props: ["label"], template: '<span class="badge">{{ label }}</span>' },
	Button: { props: ["label"], template: "<button>{{ label }}</button>" },
}));
vi.mock("@/pages/agents/components/SiteLoginDialog.vue", () => ({
	default: { template: "<div />" },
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

describe("Sign in card", () => {
	const card = { kind: "login_request", host: "example.com" };

	it("offers I already signed in only where the host listens, and emits it", async () => {
		const deaf = mount(PendingCard, { props: { card, itemId: "t1" } });
		expect(deaf.find("[data-signed-in]").exists()).toBe(false);
		const w = mount(PendingCard, { props: { card, itemId: "t1", onSignedIn: () => {} } });
		await w.find("[data-signed-in]").trigger("click");
		expect(w.emitted("signed-in")).toHaveLength(1);
	});
});
