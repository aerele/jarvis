import { describe, it, expect, vi, beforeEach } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";
import fs from "node:fs";
import path from "node:path";

/** Review > Skill candidates: org-level list with Apply to skills / Reject; History on demand. */

vi.mock("frappe-ui", () => ({
	FeatherIcon: { name: "FeatherIcon", props: ["name"], template: "<i />" },
	ListView: {
		name: "ListView",
		props: ["columns", "rows", "rowKey", "options"],
		template: `<div class="stub-list"><div v-for="row in rows" :key="row[rowKey]" class="stub-row"><div v-for="c in columns" :key="c.key"><slot name="cell" :column="c" :row="row" :item="row[c.key]" /></div></div></div>`,
	},
	ListHeader: { name: "ListHeader", template: "<div />" },
	ListHeaderItem: { name: "ListHeaderItem", props: ["item"], template: "<div />" },
	ListRows: { name: "ListRows", template: "<div />" },
	Button: {
		name: "Button",
		props: ["label", "variant", "loading", "disabled", "theme", "iconLeft"],
		emits: ["click"],
		template: `<button class="stub-button" @click="$emit('click', $event)">{{ label }}</button>`,
	},
	Badge: {
		name: "Badge",
		props: ["label", "theme"],
		template: `<span class="badge">{{ label }}</span>`,
	},
	toast: { error: vi.fn(), success: vi.fn() },
}));
vi.mock("@/branding", () => ({ brand: { agentName: "Jarvis" } }));
vi.mock("@/lib/errors", () => ({ errHtml: (e) => String(e) }));
vi.mock("@/components/JvSpinner.vue", () => ({ default: { template: "<span />" } }));
vi.mock("@/utils/datetime", () => ({ timeAgo: () => "today", exactDate: (d) => String(d) }));

const api = vi.hoisted(() => ({
	listSkillCandidates: vi.fn(),
	applyCandidateToSkills: vi.fn(),
	rejectCandidate: vi.fn(),
	listCandidateHistory: vi.fn(),
}));
vi.mock("@/api/learning", () => api);

import SkillCandidates from "./SkillCandidates.vue";

const ROW = {
	name: "JLP-1",
	statement: "Quotations are usually valid for 30 days.",
	area: "Selling",
	evidence: "48 of 50 documents",
	strength: "High",
	changed: false,
};

function btn(w, text) {
	return w.findAll(".stub-button").find((b) => b.text() === text);
}

describe("SkillCandidates", () => {
	beforeEach(() => vi.clearAllMocks());

	it("empty state explains the page", async () => {
		api.listSkillCandidates.mockResolvedValue({ rows: [] });
		const w = mount(SkillCandidates);
		await flushPromises();
		expect(w.text()).toContain("No skill candidates");
		expect(w.emitted("count")[0]).toEqual([0]);
	});

	it("lists org-level findings with Apply to skills and Reject, no extra text", async () => {
		api.listSkillCandidates.mockResolvedValue({ rows: [ROW] });
		const w = mount(SkillCandidates);
		await flushPromises();
		expect(w.text()).toContain("Organisation level");
		expect(w.text()).toContain("Quotations are usually valid for 30 days.");
		expect(w.text()).not.toContain("When Behavioural Learning finds");
		expect(btn(w, "Apply to skills")).toBeTruthy();
		expect(btn(w, "Reject")).toBeTruthy();
	});

	it("Apply to skills removes the row and updates the count", async () => {
		api.listSkillCandidates.mockResolvedValue({ rows: [ROW] });
		api.applyCandidateToSkills.mockResolvedValue({ ok: true, applied: true });
		const w = mount(SkillCandidates);
		await flushPromises();
		await btn(w, "Apply to skills").trigger("click");
		await flushPromises();
		expect(api.applyCandidateToSkills).toHaveBeenCalledWith("JLP-1");
		expect(w.text()).toContain("No skill candidates");
		expect(w.emitted("count").at(-1)).toEqual([0]);
		expect(w.emitted("applied")).toBeTruthy();
	});

	it("Reject removes the row", async () => {
		api.listSkillCandidates.mockResolvedValue({ rows: [ROW] });
		api.rejectCandidate.mockResolvedValue({ ok: true });
		const w = mount(SkillCandidates);
		await flushPromises();
		await btn(w, "Reject").trigger("click");
		await flushPromises();
		expect(api.rejectCandidate).toHaveBeenCalledWith("JLP-1");
		expect(w.text()).not.toContain("Quotations are usually valid");
	});

	it("History shows only when asked", async () => {
		api.listSkillCandidates.mockResolvedValue({ rows: [ROW] });
		api.listCandidateHistory.mockResolvedValue({
			rows: [
				{
					name: "JLP-0",
					statement: "Naming series ACC-SINV",
					decision: "Applied",
					by: "Admin",
					at: "2026-11-01",
				},
			],
			has_more: false,
		});
		const w = mount(SkillCandidates);
		await flushPromises();
		expect(api.listCandidateHistory).not.toHaveBeenCalled();
		expect(w.text()).not.toContain("Naming series ACC-SINV");
		await w.setProps({ history: true }); // the host's History button
		await flushPromises();
		expect(api.listCandidateHistory).toHaveBeenCalledTimes(1);
		expect(w.text()).toContain("Naming series ACC-SINV");
		expect(w.text()).toContain("Applied");
		expect(w.text()).not.toContain("Quotations are usually valid");
		await w.setProps({ history: false }); // Back to candidates
		expect(w.text()).toContain("Quotations are usually valid");
	});

	it("has no History button of its own (it is on the host's tab row)", async () => {
		api.listSkillCandidates.mockResolvedValue({ rows: [ROW] });
		const w = mount(SkillCandidates);
		await flushPromises();
		expect(btn(w, "History")).toBeFalsy();
	});
});

describe("Review tab: the History button sits on the tab row", () => {
	// ReviewTab is too large to mount here, so read its template.
	const src = fs.readFileSync(
		path.resolve(__dirname, "../../pages/skills/ReviewTab.vue"),
		"utf8"
	);

	it("is in the same row as the queue tabs, pushed right", () => {
		const row = src.slice(src.indexOf("setQueueType('promotions')"), src.indexOf("<SyncPill"));
		expect(row).toMatch(/class="ml-auto"/);
		expect(row).toContain("candidatesHistory ? 'Back to candidates' : 'History'");
	});

	it("drives the candidates list through v-model:history", () => {
		expect(src).toContain('v-model:history="candidatesHistory"');
	});
});
