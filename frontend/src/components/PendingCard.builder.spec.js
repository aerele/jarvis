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

// save_agent / save_routine (Amendments 9): the person sees exactly what is saved.
const agentCard = (overrides = {}) => ({
	kind: "agent",
	action: "create",
	agent: "",
	name: "Helper",
	current_name: "",
	shared_with: 0,
	enabled: true,
	model: "Workspace default",
	model_changed: true,
	memory: true,
	tools: { changed: true, count: 3, read: ["get_list"], write: ["delete_doc", "send_email"] },
	connector_actions: {
		changed: true,
		count: 1,
		items: [{ connector: "c1", label: "GitHub", action: "create_issue" }],
	},
	skills: { changed: true, count: 1, items: ["gst-check"] },
	instructions: { changed: true, text: "Follow up on quotes.\nNever promise a price." },
	...overrides,
});

const routineCard = (overrides = {}) => ({
	kind: "routine",
	title: "Quotation follow-up",
	agent: "a1",
	agent_name: "Quote helper",
	agent_owner: "",
	trigger: {
		type: "schedule",
		text: "Every weekday at 9:00 AM",
		schedule_text: "Every weekday at 9:00 AM",
		schedule_custom: false,
		cron: "0 9 * * 1-5",
		timezone: "Asia/Kolkata",
		next_run: "Mon, 1 Dec 2026 at 9:00 am (Asia/Kolkata)",
		doctype: "",
		event: "",
		condition: "",
	},
	steps: ["Find open quotations (Quotation)", "Write each email", "You approve the emails"],
	will: ["Will send emails about Quotation records."],
	max_items: 50,
	max_model_calls: 60,
	enabled: false,
	...overrides,
});

describe.each([
	["desktop", PendingCard],
	["phone", PwaPendingCard],
])("%s PendingCard agent kind", (_where, Card) => {
	it("passes the CARD_KINDS gate", () => {
		expect(pendingCardOf({ preview: { card: agentCard() } })).toBeTruthy();
		expect(pendingCardOf({ preview: { card: routineCard() } })).toBeTruthy();
	});

	it("lists every tool, flags the ones that change or send, and says ON", () => {
		const w = mount(Card, { props: { card: agentCard() } });
		const text = w.text();
		expect(text).toContain("Create agent");
		expect(text).toContain("Helper");
		expect(text).toContain("Can read");
		expect(text).toContain("get_list");
		expect(text).toContain("Can change or send");
		expect(text).toContain("delete_doc");
		expect(text).toContain("send_email");
		expect(text).toContain("GitHub: create_issue");
		expect(text).toContain("gst-check");
		expect(text).toContain("Workspace default");
		const badges = w.findAll(".badge").map((b) => b.text());
		expect(badges).toContain("On");
		expect(badges).toContain("Can change or send");
	});

	it("shows a new or changed skill's one line under its name (UX-2)", () => {
		const card = agentCard({
			skills: {
				changed: true,
				count: 2,
				items: ["gst-check", "late-fee"],
				notes: [
					{ name: "late-fee", description: "Adds the late fee line.", change: "new" },
				],
			},
		});
		const items = mount(Card, { props: { card } })
			.findAll("li")
			.map((li) => li.text());
		expect(items).toContain("gst-check");
		expect(items.find((t) => t.startsWith("late-fee"))).toContain("Adds the late fee line.");
	});

	it("shows skill names alone on a card from before notes", () => {
		const text = mount(Card, { props: { card: agentCard() } }).text();
		expect(text).toContain("gst-check");
	});

	it("shows the apps, web search and avatar the person approves (BLD-3)", () => {
		const card = agentCard({
			apps: {
				changed: true,
				count: 2,
				items: [
					{ key: "gh", label: "GitHub" },
					{ key: "gm", label: "Gmail" },
				],
			},
			web: true,
			web_changed: true,
			avatar: { shape: "star", color: "blue", changed: true },
		});
		const text = mount(Card, { props: { card } }).text();
		expect(text).toContain("GitHub");
		expect(text).toContain("Gmail");
		expect(text).toContain("Web search");
		expect(text).toContain("Avatar");
		expect(text).toContain("star, blue");
	});

	it("shows nothing extra for an update with no apps, web or avatar change", () => {
		const card = agentCard({
			action: "update",
			current_name: "Helper",
			apps: { changed: false, count: 1, items: [] },
			web: true,
			web_changed: false,
			avatar: { shape: "star", color: "blue", changed: false },
		});
		const text = mount(Card, { props: { card } }).text();
		expect(text).not.toContain("Apps");
		expect(text).not.toContain("Web search");
		expect(text).not.toContain("Avatar");
	});

	it("says a new agent is a draft only the owner sees (BLD-1)", () => {
		const w = mount(Card, { props: { card: agentCard({ is_draft: true }) } });
		expect(w.text()).toContain("Draft");
		expect(w.findAll(".badge").map((b) => b.text())).toContain("Only you");
	});

	it("says when a save takes a draft live (BLD-1)", () => {
		const card = agentCard({ action: "update", is_draft: false, goes_live: true });
		const text = mount(Card, { props: { card } }).text();
		expect(text).toContain("Goes live");
		expect(text).not.toContain("Only you");
	});

	it("lists the test questions with the expected answers (BLD-5)", () => {
		const card = agentCard({
			tests: {
				changed: true,
				count: 1,
				items: [{ question: "Who owes us most?", expect: "Asha Traders, 42,000" }],
			},
		});
		const text = mount(Card, { props: { card } }).text();
		expect(text).toContain("Test questions");
		expect(text).toContain("Who owes us most?");
		expect(text).toContain("Expected: Asha Traders, 42,000");
	});

	it("shows the full instructions as text in a scrolling block", () => {
		const w = mount(Card, { props: { card: agentCard() } });
		const pre = w.find("pre");
		expect(pre.text()).toBe("Follow up on quotes.\nNever promise a price.");
	});

	it("says Off when the agent is saved switched off", () => {
		const w = mount(Card, { props: { card: agentCard({ enabled: false }) } });
		expect(w.findAll(".badge").map((b) => b.text())).toContain("Off");
	});

	it("names the agent that is changed, the new name and who it is shared with", () => {
		const card = agentCard({
			action: "update",
			agent: "b1",
			name: "Foo",
			current_name: "Payroll bot",
			shared_with: 2,
			tools: { changed: false, count: 4, read: [], write: [] },
			instructions: { changed: false, text: "" },
			skills: { changed: false, count: 0, items: [] },
			connector_actions: { changed: false, count: 0, items: [] },
			model_changed: false,
		});
		const text = mount(Card, { props: { card } }).text();
		expect(text).toContain("Update agent");
		expect(text).toContain("Payroll bot");
		expect(text).toContain("New name");
		expect(text).toContain("Foo");
		expect(text).toContain("Shared with 2 people or roles");
		expect(text).toContain("Tools: unchanged (4)");
		expect(text).toContain("Instructions: unchanged");
		expect(text).not.toContain("Can read");
	});

	it("renders names and instructions as text, never as markup", () => {
		const card = agentCard({
			name: "<img src=x onerror=alert(1)>",
			instructions: { changed: true, text: "<img src=y onerror=alert(2)>" },
		});
		const w = mount(Card, { props: { card } });
		expect(w.find("img").exists()).toBe(false);
		expect(w.text()).toContain("<img src=y onerror=alert(2)>");
	});
});

describe.each([
	["desktop", PendingCard],
	["phone", PwaPendingCard],
])("%s PendingCard routine kind", (_where, Card) => {
	it("a card parked before proposals (no action) shows the agent, the trigger, every step, the will lines and the caps", () => {
		const text = mount(Card, { props: { card: routineCard() } }).text();
		expect(text).toContain("Save routine");
		expect(text).toContain("Quotation follow-up");
		expect(text).toContain("Quote helper");
		expect(text).toContain("Every weekday at 9:00 AM");
		expect(text).not.toContain("0 9 * * 1-5");
		expect(text).toContain("Mon, 1 Dec 2026 at 9:00 am");
		expect(text).toContain("Find open quotations (Quotation)");
		expect(text).toContain("You approve the emails");
		expect(text).toContain("Will send emails about Quotation records.");
		expect(text).toContain("50");
		expect(text).toContain("60");
		expect(text).toContain("Saved switched off");
	});

	it("keeps the raw schedule text to a small second line, and only when it could not be said", () => {
		const custom = routineCard({
			trigger: {
				...routineCard().trigger,
				text: "On a custom schedule",
				schedule_text: "On a custom schedule",
				schedule_custom: true,
				cron: "0 9 * * 1,3",
			},
		});
		const w = mount(Card, { props: { card: custom } });
		expect(w.text()).toContain("On a custom schedule");
		const raw = w.find("[data-raw-schedule]");
		expect(raw.exists()).toBe(true);
		expect(raw.text()).toContain("0 9 * * 1,3");
		expect(raw.classes().join(" ")).toMatch(/text-(xs|sm)/);
		const plain = mount(Card, { props: { card: routineCard() } });
		expect(plain.find("[data-raw-schedule]").exists()).toBe(false);
	});

	it("names the owner of a shared agent and a document event", () => {
		const card = routineCard({
			agent_owner: "Asha Rao",
			trigger: {
				type: "document_event",
				text: "When a Note is created",
				cron: "",
				timezone: "",
				next_run: "",
				doctype: "Note",
				event: "after_insert",
				condition: '{"title": "Open"}',
			},
			will: [],
		});
		const text = mount(Card, { props: { card } }).text();
		expect(text).toContain("Asha Rao");
		expect(text).toContain("When a Note is created");
		expect(text).toContain('{"title": "Open"}');
	});

	it("says which holidays a schedule skips, and nothing when it skips none", () => {
		const card = routineCard({
			trigger: { ...routineCard().trigger, holidays: "Skips the holidays in Office 2026" },
		});
		expect(mount(Card, { props: { card } }).text()).toContain(
			"Skips the holidays in Office 2026"
		);
		expect(mount(Card, { props: { card: routineCard() } }).text()).not.toContain("Holidays");
	});

	it("renders a step label as text, never as markup", () => {
		const card = routineCard({ steps: ["<img src=x onerror=alert(1)>"] });
		const w = mount(Card, { props: { card } });
		expect(w.find("img").exists()).toBe(false);
	});

	it("shows an update's changes before and after, and the old lines when there is no diff", () => {
		const update = {
			action: "update",
			routine: "r1",
			current_title: "Quotation follow-up",
			before: "3 steps, Every Monday at 9:00 AM",
		};
		const card = routineCard({
			...update,
			diff: [
				{ label: "When", from: "Every Monday at 9:00 AM", to: "Every Monday at 10:00 AM" },
				{ label: "Changes", from: "Runs by itself", to: "Asks you first" },
			],
		});
		const text = mount(Card, { props: { card } }).text();
		expect(text).toContain("Change routine");
		expect(text).toContain("Every Monday at 9:00 AM → Every Monday at 10:00 AM");
		expect(text).toContain("Runs by itself → Asks you first");
		expect(text).not.toContain("3 steps, Every Monday at 9:00 AM");
		const old = mount(Card, { props: { card: routineCard(update) } }).text();
		expect(old).toContain("3 steps, Every Monday at 9:00 AM");
	});

	it("shows When once on an update whose diff has it (wave 31: When showed twice)", () => {
		const card = routineCard({
			action: "update",
			routine: "r1",
			current_title: "Overdue digest",
			diff: [
				{
					label: "When",
					from: "Every Monday at 9:00 AM",
					to: "Every weekday at 10:00 AM",
				},
			],
		});
		const w = mount(Card, { props: { card } });
		const labels = w.findAll("span").filter((s) => s.text() === "When");
		expect(labels).toHaveLength(1);
		const other = routineCard({
			action: "update",
			routine: "r1",
			current_title: "Overdue digest",
			diff: [{ label: "Changes", from: "Runs by itself", to: "Asks you first" }],
		});
		const kept = mount(Card, { props: { card: other } }).findAll("span");
		expect(kept.filter((s) => s.text() === "When")).toHaveLength(1);
	});
});
