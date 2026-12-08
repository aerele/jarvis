import { describe, it, expect, vi } from "vitest";
import { mount } from "@vue/test-utils";

// frappe-ui does not load under vitest: a Badge that renders its label as text.
vi.mock("frappe-ui", () => ({
	Badge: {
		props: ["label", "theme", "variant", "size"],
		template: '<span class="badge" :data-theme="theme">{{ label }}<slot /></span>',
	},
}));

import { pendingCardOf } from "@/lib/actionSummary";
import PendingCard from "./PendingCard.vue";
import PwaPendingCard from "../../../pwa/src/components/PendingCard.vue";

// save_agent with template (TPL-2 S2): the card of "Save as template", as
// jarvis.agents.builder_templates.card builds it.
const RESIDUAL =
	"Jarvis checks for names, numbers and secrets, but cannot catch everything. Read it before you share.";
const templateCard = (overrides = {}) => ({
	kind: "template",
	action: "create",
	agent: "UA-0007",
	agent_name: "Collections",
	name: "Collections watch",
	current_name: "",
	summary: "Lists overdue invoices each week.",
	version: 1,
	brief: true,
	skills: ["dunning-tone"],
	routines: [{ routine: "RT-1", title: "Weekly digest", when: "Every Monday at 9:00 AM" }],
	questions: [
		{
			key: "amount",
			text: "Call customers above which amount?",
			now: "50000",
			where: "The instructions, Step 1 of Weekly digest",
		},
		{ key: "warehouse", text: "Which warehouse?", now: "", where: "Step 1 of Weekly digest" },
	],
	stripped: [
		"Company notes are left out.",
		"Telegram is left out. It is set up in Settings only.",
	],
	residual: RESIDUAL,
	shared_with: 0,
	sharing: "Only you see it. Share it on the Agents page.",
	...overrides,
});

describe.each([
	["desktop", PendingCard],
	["phone", PwaPendingCard],
])("%s PendingCard template kind", (_where, Card) => {
	it("passes the CARD_KINDS gate", () => {
		expect(pendingCardOf({ preview: { card: templateCard() } })).toBeTruthy();
	});

	it("shows the name, the agent, what is kept, the questions with their value now", () => {
		const text = mount(Card, { props: { card: templateCard() } }).text();
		expect(text).toContain("Save as template");
		expect(text).toContain("Collections watch");
		expect(text).toContain("From agent");
		expect(text).toContain("Collections");
		expect(text).toContain("Lists overdue invoices each week.");
		expect(text).toContain("Kept");
		expect(text).toContain("dunning-tone");
		expect(text).toContain("Weekly digest");
		expect(text).toContain("Every Monday at 9:00 AM");
		expect(text).toContain("Call customers above which amount?");
		expect(text).toContain("Now: 50000");
		expect(text).toContain("Used in: The instructions, Step 1 of Weekly digest");
		// A record question keeps no value: the new owner picks their own.
		expect(text).toContain("Which warehouse?");
		expect(text.match(/Now:/g)).toHaveLength(1);
		expect(text).not.toContain("Version");
	});

	it("folds what is left out and always shows the check's limit and who sees it", () => {
		const w = mount(Card, { props: { card: templateCard() } });
		const folded = w.find("details");
		expect(folded.exists()).toBe(true);
		expect(folded.attributes("open")).toBeUndefined();
		expect(folded.text()).toContain("Left out (2)");
		expect(folded.text()).toContain("Company notes are left out.");
		expect(w.text()).toContain(RESIDUAL);
		expect(w.text()).toContain("Only you see it. Share it on the Agents page.");
		expect(w.text()).toContain("Only you");
	});

	it("a save again says new version, the version, a new name, and that it is shared", () => {
		const card = templateCard({
			action: "update",
			current_name: "Collections watch",
			name: "Collections watch v2",
			version: 3,
			shared_with: 2,
			sharing: "It is shared with 2 people or roles. They see this new version.",
		});
		const text = mount(Card, { props: { card } }).text();
		expect(text).toContain("Save new version");
		expect(text).toContain("New name");
		expect(text).toContain("Collections watch v2");
		expect(text).toContain("Version");
		expect(text).toContain("3");
		expect(text).toContain("They see this new version.");
		expect(text).toContain("Shared");
	});

	it("shows apps, connector actions, the money cap, steps per routine and asks-first", () => {
		const card = templateCard({
			apps: ["github", "gmail"],
			connector_actions: ["github: create_issue"],
			money_cap: "Set by a question",
			routines: [
				{ routine: "RT-1", title: "Weekly digest", when: "", steps: 3, ask_first: false },
				{ routine: "RT-2", title: "Daily check", when: "", steps: 1, ask_first: true },
			],
		});
		const text = mount(Card, { props: { card } }).text();
		expect(text).toContain("Apps");
		expect(text).toContain("gmail");
		expect(text).toContain("Connector actions");
		expect(text).toContain("github: create_issue");
		expect(text).toContain("Can change or send");
		expect(text).toContain("Money cap");
		expect(text).toContain("Set by a question");
		expect(text).toMatch(/3 steps\s*·\s*Runs without asking/);
		expect(text).toMatch(/1 step\s*·\s*Asks you first/);
	});

	it("shows a question's choices and its lowest and highest answer", () => {
		const card = templateCard({
			questions: [
				{
					key: "tone",
					text: "Which tone?",
					now: "firm",
					where: "The instructions",
					choices: ["firm", "soft"],
					range: "",
				},
				{
					key: "days",
					text: "After how many days?",
					now: "30",
					where: "Step 1 of Weekly digest",
					choices: [],
					range: "Between 1 and 90",
				},
			],
		});
		const text = mount(Card, { props: { card } }).text();
		expect(text).toContain("Choices: firm, soft");
		expect(text).toContain("Between 1 and 90");
		expect(text.match(/Choices:/g)).toHaveLength(1);
	});

	it("an older card with none of the new fields shows no new lines", () => {
		const text = mount(Card, { props: { card: templateCard() } }).text();
		for (const word of ["Apps", "Connector actions", "Money cap", "Choices:", " step"]) {
			expect(text).not.toContain(word);
		}
	});

	it("an empty template still reads plainly: no lists, no fold", () => {
		const card = templateCard({
			skills: [],
			routines: [],
			questions: [],
			stripped: [],
			brief: false,
		});
		const w = mount(Card, { props: { card } });
		expect(w.find("details").exists()).toBe(false);
		expect(w.text()).toContain("None");
	});
});

describe("an older client that does not know the kind", () => {
	it("gets no structured card (it shows the raw preview and the summary line)", () => {
		// What an old build does with kind `template`: the same as any unknown kind.
		expect(
			pendingCardOf({ preview: { card: { kind: "template-from-the-future" } } })
		).toBeNull();
	});
});
