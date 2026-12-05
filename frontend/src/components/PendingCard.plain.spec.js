import { describe, it, expect, vi } from "vitest";
import { mount } from "@vue/test-utils";

// frappe-ui does not load under vitest: a Badge that renders its label as text.
vi.mock("frappe-ui", () => ({
	Badge: {
		props: ["label", "theme", "variant", "size"],
		template: '<span class="badge" :data-theme="theme">{{ label }}<slot /></span>',
	},
}));

import { pendingCardOf, plainSummary, plainToolLabel } from "@/lib/actionSummary";
import PendingCard from "./PendingCard.vue";
import PwaPendingCard from "../../../pwa/src/components/PendingCard.vue";

// Amendments 15 (plain confirm cards): jarvis.chat.confirm_card._change_card and the
// level / Custom save cards of jarvis.agents.builder.
const COMMENT = "Called the customer.\nThey pay <b>Friday</b>.";
const changeCard = (overrides = {}) => ({
	kind: "change",
	headline: "Add a comment on Sales Order SAL-ORD-2026-00005",
	doctype: "Sales Order",
	count: 1,
	targets: ["SAL-ORD-2026-00005"],
	extra: 0,
	rows: [],
	text: { label: "Comment", body: COMMENT },
	...overrides,
});

const agentCard = (overrides = {}) => ({
	kind: "agent",
	action: "create",
	agent: "",
	name: "Helper",
	current_name: "",
	shared_with: 0,
	enabled: true,
	ability: "read",
	ability_label: "Read only",
	ability_lines: ["Read your ERP data", "Make PDF and Excel files from your data"],
	ability_changed: true,
	model: "Workspace default",
	model_changed: true,
	memory: true,
	tools: { changed: true, count: 46, read: [], write: [], files: [], routines: [] },
	connector_actions: { changed: true, count: 0, items: [] },
	skills: { changed: true, count: 0, items: [] },
	instructions: { changed: true, text: "Help." },
	...overrides,
});

describe.each([
	["desktop", PendingCard],
	["phone", PwaPendingCard],
])("%s PendingCard plain cards", (_where, Card) => {
	it("passes the CARD_KINDS gate", () => {
		expect(pendingCardOf({ preview: { card: changeCard() } })).toBeTruthy();
	});

	it("leads with the plain headline and shows the whole comment as text", () => {
		const w = mount(Card, { props: { card: changeCard() } });
		expect(w.text()).toContain("Add a comment on Sales Order SAL-ORD-2026-00005");
		expect(w.text()).not.toContain("add_comment");
		const pre = w.find("pre");
		expect(pre.text()).toBe(COMMENT);
		// Escaped, never v-html: the tag is text, not an element.
		expect(w.find("b").exists()).toBe(false);
	});

	it("lists every record of a batch", () => {
		const names = Array.from({ length: 25 }, (_, i) => `SO-${i}`);
		const w = mount(Card, {
			props: {
				card: changeCard({
					headline: "Add a comment on 25 Sales Orders",
					count: 25,
					targets: names,
				}),
			},
		});
		expect(w.findAll("li").map((li) => li.text())).toEqual(names);
		expect(w.text()).toContain("25");
	});

	it("shows the old and the new text of an edited comment", () => {
		const w = mount(Card, {
			props: {
				card: changeCard({
					headline: "Change a comment on ToDo T-1",
					text: { label: "New text", body: "New note" },
					old_text: { label: "Current text", body: "Old note" },
				}),
			},
		});
		const pres = w.findAll("pre").map((p) => p.text());
		expect(pres).toEqual(["Old note", "New note"]);
		expect(w.text()).toContain("Current text");
		expect(w.text()).toContain("New text");
	});

	it("shows the tag of a tag change as a row", () => {
		const w = mount(Card, {
			props: {
				card: changeCard({
					headline: "Add the tag vip to Customer Acme",
					rows: [{ label: "Tag", value: "vip" }],
					text: undefined,
				}),
			},
		});
		expect(w.text()).toContain("Tag");
		expect(w.text()).toContain("vip");
		expect(w.find("pre").exists()).toBe(false);
	});

	it("shows a level save as its label and plain lines, with no tool names", () => {
		const w = mount(Card, { props: { card: agentCard() } });
		const text = w.text();
		expect(text).toContain("Read only");
		expect(text).toContain("Read your ERP data");
		expect(text).toContain("Make PDF and Excel files from your data");
		expect(text).not.toContain("Can read");
		expect(text).not.toContain("Can change or send");
		expect(text).not.toMatch(/[a-z]+_[a-z_]+/);
	});

	it("shows a Custom save by name in true groups", () => {
		const w = mount(Card, {
			props: {
				card: agentCard({
					ability: "custom",
					ability_label: "Custom",
					ability_lines: [],
					tools: {
						changed: true,
						count: 6,
						read: ["get_list"],
						write: ["send_email"],
						files: ["download_pdf", "export_excel"],
						routines: ["propose_routine"],
					},
				}),
			},
		});
		const text = w.text();
		expect(text).toContain("Can read");
		expect(text).toContain("get_list");
		expect(text).toContain("Can change or send");
		expect(text).toContain("send_email");
		expect(text).toContain("Makes files");
		expect(text).toContain("download_pdf");
		expect(text).toContain("Adds routines to itself");
		expect(text).toContain("propose_routine");
		// Files and routines are not listed under "change or send".
		const sendList = w.findAll("ul")[1].text();
		expect(sendList).toBe("send_email");
	});

	it("still draws a card parked before the new keys", () => {
		const old = agentCard({ ability_lines: undefined });
		old.tools = { changed: true, count: 2, read: ["get_list"], write: ["send_email"] };
		const w = mount(Card, { props: { card: old } });
		expect(w.text()).toContain("get_list");
		expect(w.text()).toContain("send_email");
	});
});

describe("plain tool labels", () => {
	it("names the curated writes in plain words", () => {
		expect(plainToolLabel("add_comment")).toBe("Add a comment");
		expect(plainToolLabel("jarvis__remove_tag")).toBe("Remove a tag");
		expect(plainToolLabel("some_new_tool")).toBe("Some new tool");
	});

	it("turns the fallback summary into plain words", () => {
		expect(
			plainSummary("add_comment doctype=Sales Order name=SAL-ORD-2026-00005", "add_comment")
		).toBe("Add a comment: Sales Order SAL-ORD-2026-00005");
		expect(plainSummary("add_tag", "add_tag")).toBe("Add a tag");
		expect(plainSummary("Create agent Helper", "save_agent")).toBe("Create agent Helper");
		expect(plainSummary("", "run_method")).toBe("Run method");
	});
});
