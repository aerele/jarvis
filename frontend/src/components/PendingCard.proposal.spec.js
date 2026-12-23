// A new routine from chat is only proposed: its card has Review steps and no Confirm. A change
// to an existing routine keeps its confirm card.
import { describe, it, expect, vi } from "vitest";
import { mount } from "@vue/test-utils";

vi.mock("@/api/agentsFramework", () => ({}));
vi.mock(
	"frappe-ui",
	async () => (await import("@/pages/agents/components/frappeUiStubs.js")).stubs
);

import { pendingCardOf } from "@/lib/actionSummary";
import { approvalViewOf, carriesOwnButtons } from "@/lib/approvalCardView";
import { proposalRoute } from "@/lib/routineProposal";
import ApprovalCard from "./chat/ApprovalCard.vue";
import PendingCard from "./PendingCard.vue";
import PwaPendingCard from "../../../pwa/src/components/PendingCard.vue";

const BASE = {
	kind: "routine",
	title: "Monday to dos",
	agent: "UA-1",
	agent_name: "Helper",
	trigger: { type: "schedule", text: "Every Monday", schedule_text: "Every Monday at 9:00 AM" },
	steps: ["1. Find to dos", "2. Find more"],
	will: [],
	max_items: 50,
	max_model_calls: 20,
};
const PROPOSAL = { ...BASE, action: "propose" };
const UPDATE = {
	...BASE,
	action: "update",
	current_title: "Monday to dos",
	diff: [{ label: "Steps", from: "1 step", to: "2 steps" }],
};

describe("a new routine's proposal card", () => {
	it("shows the title, Not saved yet, the count and when, with Review steps and Discard", () => {
		expect(pendingCardOf({ preview: { card: PROPOSAL } })).toBeTruthy();
		const w = mount(PendingCard, {
			props: { card: PROPOSAL, itemId: "PA-1", onDismiss: () => {} },
		});
		expect(w.find("[data-proposal-head]").text()).toBe("Monday to dos");
		expect(w.find("[data-proposal-line]").text()).toBe(
			"Not saved yet. 2 steps. Every Monday at 9:00 AM"
		);
		expect(w.find("[data-review-steps]").text()).toBe("Review steps");
		expect(w.find("[data-proposal-discard]").exists()).toBe(true);
		expect(w.text()).not.toContain("Save routine");
		expect(proposalRoute(PROPOSAL, "PA-1")).toEqual({
			name: "RoutineBuilder",
			params: { agent: "UA-1", routine: "new" },
			query: { proposal: "PA-1" },
		});
	});

	it("Discard asks the chat to drop the card", async () => {
		const onDismiss = vi.fn();
		const w = mount(PendingCard, { props: { card: PROPOSAL, itemId: "PA-1", onDismiss } });
		await w.find("[data-proposal-discard]").trigger("click");
		expect(onDismiss).toHaveBeenCalledTimes(1);
	});

	it("the chat's shell draws no Confirm for it, and still does for a change", () => {
		const proposal = mount(ApprovalCard, {
			props: { view: approvalViewOf(PROPOSAL), bodyOnly: carriesOwnButtons(PROPOSAL) },
		});
		expect(proposal.find("[data-approval-primary]").exists()).toBe(false);
		expect(proposal.find("h3").text()).toBe("Monday to dos");
		const change = mount(ApprovalCard, {
			props: { view: approvalViewOf(UPDATE), bodyOnly: carriesOwnButtons(UPDATE) },
		});
		expect(change.find("[data-approval-primary]").text()).toBe("Save");
		expect(mount(PendingCard, { props: { card: UPDATE } }).text()).toContain(
			"Change routine · Monday to dos"
		);
	});
});

describe("the phone's routine card", () => {
	it("says a new routine is not saved yet, and a change still says it changes it", () => {
		const text = mount(PwaPendingCard, { props: { card: PROPOSAL } }).text();
		expect(text).toContain("New routine, not saved yet · Monday to dos");
		expect(text).not.toContain("Save routine");
		expect(mount(PwaPendingCard, { props: { card: UPDATE } }).text()).toContain(
			"Change routine · Monday to dos"
		);
	});
});
