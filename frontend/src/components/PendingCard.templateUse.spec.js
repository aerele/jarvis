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

// save_agent with template use (TPL-2 S3): the agent card of a new draft made from a site
// template, as jarvis.agents.builder_template_use.card builds it (builder.agent_card_of plus
// from_template, answers, routines and the folded brief).
const section = (count, extra = {}) => ({ changed: true, count, ...extra });
const madeCard = (overrides = {}) => ({
	kind: "agent",
	action: "create",
	agent: "",
	name: "Collections",
	current_name: "",
	shared_with: 0,
	enabled: true,
	is_draft: true,
	goes_live: false,
	ability: "change",
	ability_label: "Standard",
	ability_lines: ["Reads and changes records; each change asks first"],
	ability_changed: true,
	model: "Workspace default",
	model_changed: true,
	memory: true,
	memory_changed: true,
	web: true,
	web_changed: true,
	apps: section(0, { items: [] }),
	avatar: { shape: "", color: "", changed: false },
	tools: section(12, { read: [], write: [], files: [], routines: [] }),
	connector_actions: section(0, { items: [] }),
	skills: section(1, { items: ["dunning-tone"], notes: [] }),
	tests: section(0, { items: [] }),
	instructions: {
		changed: true,
		text: "You chase overdue invoices above 50000.",
		folded: true,
	},
	from_template: {
		template: "site.collections-watch-1a2b",
		name: "Collections watch",
		version: 3,
		by: "Priya",
	},
	answers: [{ key: "amount", text: "Call customers above which amount?", answer: "50000" }],
	routines: [
		{
			title: "Weekly digest",
			when: "Every Monday at 9:00 AM",
			steps: ["1. Find Sales Invoice records: name.", "2. Tell you: the summary."],
			ask_first: true,
			ask_first_forced: true,
		},
	],
	routines_off: true,
	...overrides,
});

describe.each([
	["desktop", PendingCard],
	["phone", PwaPendingCard],
])("%s PendingCard agent made from a template", (_where, Card) => {
	it("passes the CARD_KINDS gate", () => {
		expect(pendingCardOf({ preview: { card: madeCard() } })).toBeTruthy();
	});

	it("shows the template, its version, its maker and the answers given", () => {
		const text = mount(Card, { props: { card: madeCard() } }).text();
		expect(text).toContain("Create agent");
		expect(text).toContain("From template");
		expect(text).toContain("Collections watch (version 3)");
		expect(text).toContain("by Priya");
		expect(text).toContain("Your answers");
		expect(text).toContain("Call customers above which amount?");
		expect(text).toContain("50000");
	});

	it("shows each routine with its steps, saved off, and says when it now asks first", () => {
		const text = mount(Card, { props: { card: madeCard() } }).text();
		expect(text).toContain("Weekly digest");
		expect(text).toContain("Every Monday at 9:00 AM");
		expect(text).toContain("1. Find Sales Invoice records: name.");
		expect(text).toContain("Asks you first");
		expect(text).toContain("(the template ran it by itself)");
		expect(text).toContain("Routines saved switched off");
		expect(text).toContain("Off");
	});

	it("folds the brief, but the person can open and read it", () => {
		const w = mount(Card, { props: { card: madeCard() } });
		const folded = w.findAll("details").find((d) => d.text().includes("Instructions"));
		expect(folded).toBeTruthy();
		expect(folded.attributes("open")).toBeUndefined();
		expect(folded.text()).toContain("You chase overdue invoices above 50000.");
	});

	it("a template the person made shows no maker; no forced line when it already asked", () => {
		const card = madeCard({
			from_template: { template: "site.x-1a2b", name: "Mine", version: 1, by: "" },
			routines: [{ ...madeCard().routines[0], ask_first_forced: false }],
		});
		const text = mount(Card, { props: { card } }).text();
		expect(text).toContain("Mine (version 1)");
		expect(text).not.toContain(" by ");
		expect(text).not.toContain("the template ran it by itself");
	});

	it("S3 review F1: shows the description, money cap and routine switch", () => {
		const card = madeCard({
			description: "Chases overdue invoices.",
			money_cap: "50000",
			routines_allowed: true,
		});
		const text = mount(Card, { props: { card } }).text();
		expect(text).toContain("Description");
		expect(text).toContain("Chases overdue invoices.");
		expect(text).toContain("Money cap");
		expect(text).toContain("50000");
		expect(text).toContain("Can run routines");
	});

	it("S3 review F1: every skill body is folded under a line that asks to read it", () => {
		const card = madeCard({
			skill_texts: {
				label: "Skills (1): read before you confirm",
				items: [
					{
						name: "dunning-tone",
						description: "How to write to a late payer.",
						body: "Be polite. Never threaten.",
					},
				],
			},
		});
		const w = mount(Card, { props: { card } });
		const folded = w.findAll("details").find((d) => d.text().includes("Skills (1)"));
		expect(folded).toBeTruthy();
		expect(folded.attributes("open")).toBeUndefined();
		expect(folded.text()).toContain("read before you confirm");
		expect(folded.text()).toContain("dunning-tone");
		expect(folded.text()).toContain("How to write to a late payer.");
		expect(folded.text()).toContain("Be polite. Never threaten.");
	});

	it("S3 review F1: each routine's full settings and raw values are folded", () => {
		const routine = {
			...madeCard().routines[0],
			details: [
				"Step 1, only records where: status = Overdue",
				"Step 2, the prompt: Write a short reminder.",
				"Step 3, to: accounts@example.com",
			],
			raw: '{\n "Step 2": {\n  "output_schema": {}\n }\n}',
			details_label: "Settings (4): read before you confirm",
		};
		const w = mount(Card, { props: { card: madeCard({ routines: [routine] }) } });
		const folded = w.findAll("details").find((d) => d.text().includes("Settings (4)"));
		expect(folded).toBeTruthy();
		expect(folded.attributes("open")).toBeUndefined();
		expect(folded.text()).toContain("status = Overdue");
		expect(folded.text()).toContain("Write a short reminder.");
		expect(folded.text()).toContain("accounts@example.com");
		expect(folded.text()).toContain("output_schema");
	});

	it("S3 review F1: the brief's fold says to read it", () => {
		const card = madeCard({
			instructions: {
				changed: true,
				text: "You chase overdue invoices above 50000.",
				folded: true,
				label: "Instructions: read before you confirm",
			},
		});
		const w = mount(Card, { props: { card } });
		const folded = w.findAll("details").find((d) => d.text().includes("Instructions"));
		expect(folded.find("summary").text()).toBe("Instructions: read before you confirm");
	});

	it("a hand-built agent card shows none of the template lines", () => {
		const card = madeCard({
			from_template: undefined,
			answers: undefined,
			routines: undefined,
			routines_off: undefined,
			instructions: { changed: true, text: "You help." },
		});
		const w = mount(Card, { props: { card } });
		const text = w.text();
		expect(text).not.toContain("From template");
		expect(text).not.toContain("Your answers");
		expect(text).not.toContain("Routines saved switched off");
		expect(text).not.toContain("read before you confirm");
		expect(text).not.toContain("Money cap");
		expect(text).toContain("You help.");
		expect(w.findAll("details").some((d) => d.text().includes("Instructions"))).toBe(false);
	});
});
