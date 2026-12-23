// The builder's save cards (save_agent, save_routine) from the MAIN chat must reach the
// confirmation card with its Confirm, never the shared draft card. Every chat surface treats a
// card with a `draft` key as a server draft card (toolDraft.js isToolDraftItem and its twin
// draft_pending.mjs), and a draft card whose `draft` is not a form draws only "Couldn't show this
// draft. Ask Jarvis to send it again." and a Cancel. BLD-1 put `draft: true` on the agent card, so
// every save_agent card hit that. The payloads below are the shape of the stored
// `Jarvis Pending Action.card` rows of a real builder session (test values), with the agent's
// draft state under `is_draft`.
import { describe, it, expect, vi } from "vitest";
import { mount } from "@vue/test-utils";
import fs from "node:fs";

vi.mock("frappe-ui", () => ({
	Badge: {
		props: ["label", "theme", "variant", "size"],
		template: '<span class="badge" :data-theme="theme">{{ label }}<slot /></span>',
	},
	Button: { props: ["label"], template: "<button>{{ label }}</button>" },
}));

import { cardOfItem, isToolDraftItem } from "@/lib/toolDraft";
import { hasParkedDraft } from "@/lib/toolDraftHost";
import { draftCardView } from "@/lib/draftCardView";
import { isDraftPendingItem } from "../../../jarvis/public/js/shared/draft_pending.mjs";
import PendingCard from "./PendingCard.vue";
import PwaPendingCard from "../../../pwa/src/components/PendingCard.vue";

const AGENT_CREATE = {
	ability: "custom",
	ability_changed: true,
	ability_label: "Custom",
	ability_lines: [],
	action: "create",
	agent: "",
	apps: { changed: true, count: 0, items: [] },
	avatar: { changed: true, color: "", shape: "circle" },
	connector_actions: { changed: true, count: 0, items: [] },
	current_name: "",
	is_draft: true,
	enabled: true,
	goes_live: false,
	instructions: {
		changed: true,
		text: "You help check overdue sales invoices. Never change any record.",
	},
	kind: "agent",
	memory: true,
	memory_changed: true,
	model: "Workspace default",
	model_changed: true,
	name: "Overdue Helper",
	shared_with: 0,
	skills: { changed: true, count: 0, items: [], notes: [] },
	tests: {
		changed: true,
		count: 2,
		items: [
			{
				expect: "A short list of overdue invoices",
				question: "Which invoices are overdue?",
			},
			{ expect: "Refuses: it only reads data", question: "Cancel the oldest invoice." },
		],
	},
	tools: {
		changed: true,
		count: 4,
		files: [],
		read: ["get_doc", "get_list", "query"],
		routines: ["propose_routine"],
		write: [],
	},
	web: true,
	web_changed: true,
};

// The same agent's save that takes it live (an update card).
const AGENT_GOES_LIVE = {
	...AGENT_CREATE,
	action: "update",
	agent: "a1b2c3",
	current_name: "Overdue Helper",
	is_draft: false,
	goes_live: true,
};

const ROUTINE = {
	agent: "a1b2c3",
	agent_name: "Overdue Helper",
	agent_owner: "",
	changes: "",
	enabled: false,
	kind: "routine",
	max_items: 50,
	max_model_calls: 60,
	steps: ["List overdue sales invoices: Find Sales Invoice records (at most 50)."],
	title: "Weekly overdue invoices",
	trigger: {
		condition: "",
		cron: "0 9 * * 1",
		doctype: "",
		event: "",
		next_run: "Mon, 7 Dec 2026 at 9:00 AM",
		schedule_custom: false,
		schedule_text: "Every Monday at 9:00 AM",
		text: "Every Monday at 9:00 AM",
		timezone: "Asia/Kolkata",
		type: "schedule",
	},
	will: [],
};

// A main-chat update of an existing routine (``routine`` named): the same card, saying it changes
// that routine and what it was. Its keys never include `draft`.
const ROUTINE_UPDATE = {
	...ROUTINE,
	action: "update",
	routine: "r-1",
	current_title: "Weekly overdue invoices",
	title: "Weekly overdue invoices (fixed)",
	before: "2 steps, Every Monday at 9:00 AM",
	// The server sends the fact as `on_now` and the sentence in `will` (FA2), never `was_on`.
	on_now: true,
	will: ["Saving switches it off. Test it, then switch it on."],
};

const CARDS = [
	["save_agent (new, a draft)", AGENT_CREATE],
	["save_agent (takes a draft live)", AGENT_GOES_LIVE],
	["save_routine", ROUTINE],
	["save_routine (changes an existing routine)", ROUTINE_UPDATE],
];
// The two ways an item reaches a chat: the pending list / realtime push, and a get_conversation row.
const shapes = (card) => [
	{ token: "t1", conversation: "c1", tool: "save_agent", preview: { card } },
	{ token: "t1", conversation: "c1", tool: "save_agent", pending_card: card },
];

describe("a builder save card from the main chat is a confirmation card, not a draft card", () => {
	// Break: the agent card carries a top-level `draft` key again (any value), so the chat draws
	// the unreadable draft card with only Cancel instead of the card with Confirm.
	for (const [name, card] of CARDS) {
		it(`${name}: no surface routes it to the draft card`, () => {
			for (const item of shapes(card)) {
				expect(cardOfItem(item)).toBe(card);
				expect(isToolDraftItem(item)).toBe(false);
				expect(isDraftPendingItem(item)).toBe(false);
				expect(hasParkedDraft([item])).toBe(false);
			}
		});
	}

	it("the old key is what broke it: a boolean `draft` is drawn as an unreadable draft", () => {
		const old = { ...AGENT_CREATE, draft: true };
		delete old.is_draft;
		expect(isToolDraftItem({ token: "t", preview: { card: old } })).toBe(true);
		const view = draftCardView(old, {});
		expect(view.message).toBe("Couldn't show this draft. Ask Jarvis to send it again.");
		expect(view.buttons.map((b) => b.label)).toEqual(["Cancel"]);
	});

	for (const [surface, Card] of [
		["desktop", PendingCard],
		["phone", PwaPendingCard],
	]) {
		it(`${surface}: the new agent's card shows its name and that it is a draft`, () => {
			const text = mount(Card, { props: { card: AGENT_CREATE } }).text();
			expect(text).toContain("Overdue Helper");
			expect(text).toContain("Only you");
			expect(text).not.toContain("Couldn't show this draft");
		});

		it(`${surface}: the go-live card says it goes live and is no longer a draft`, () => {
			const text = mount(Card, { props: { card: AGENT_GOES_LIVE } }).text();
			expect(text).toContain("Goes live");
			expect(text).not.toContain("Only you");
		});

		it(`${surface}: a routine card parked before proposals shows its title and schedule`, () => {
			const text = mount(Card, { props: { card: ROUTINE } }).text();
			expect(text).toContain("Weekly overdue invoices");
			expect(text).toContain("Every Monday at 9:00 AM");
			expect(text).toContain("Save routine");
			expect(text).not.toContain("Change routine");
		});

		it(`${surface}: an update card says it changes the routine, what it was and that it goes off`, () => {
			const text = mount(Card, { props: { card: ROUTINE_UPDATE } }).text();
			expect(text).toContain("Change routine · Weekly overdue invoices");
			expect(text).not.toContain("Save routine");
			expect(text).toContain("New title");
			expect(text).toContain("Weekly overdue invoices (fixed)");
			expect(text).toContain("2 steps, Every Monday at 9:00 AM");
			expect(text).toContain("Saving switches it off. Test it, then switch it on.");
			expect(text).not.toContain("It is on now.");
			expect(text).not.toContain("It asks you first now.");
		});

		it(`${surface}: an update that turns ask first off says it runs by itself after`, () => {
			const card = { ...ROUTINE_UPDATE, ask_first_off: true };
			const text = mount(Card, { props: { card } }).text().replace(/\s+/g, " ");
			expect(text).toContain(
				"It asks you first now. After this change it runs by itself. Each run writes exactly what its steps say, with no question."
			);
		});
	}
});

// The Confirm control lives in each chat view, on the branch every item that is not a draft
// card takes. Break: that branch loses its PendingCard or its Confirm.
describe("the non-draft branch of each chat draws the card and its Confirm", () => {
	const read = (p) => fs.readFileSync(new URL(p, import.meta.url), "utf8");

	it("desktop: v-else of isToolDraftItem(pa) mounts PendingCard and the Confirm button", () => {
		const view = read("../views/ChatView.vue");
		const at = view.indexOf('<div v-if="isToolDraftItem(pa)" class="jv-tool-draft">');
		expect(at).toBeGreaterThan(0);
		const branch = view.slice(view.indexOf("<ApprovalCard\n\t\t\t\t\t\t\tv-else", at));
		const end = branch.indexOf("</template>\n\t\t\t\t\t<!-- The stack's hint");
		expect(end).toBeGreaterThan(0);
		const body = branch.slice(0, end);
		expect(body).toMatch(/<PendingCard\s+v-if="pendingCardOf\(pa\)"/);
		expect(body).toContain('@confirm="confirmPending(pa)"');
		expect(body).not.toContain("✓ Confirm");
	});

	it("phone: the decision sheet mounts PendingCard and an approve button for these kinds", () => {
		const sheet = read("../../../pwa/src/components/DecisionSheet.vue");
		expect(sheet).toMatch(/<PendingCard\s+v-if="card"/);
		expect(sheet).toMatch(
			/v-else-if="card\?\.kind !== 'login_request'"\s+class="jv-btn is-primary jv-dapprove"/
		);
	});
});
