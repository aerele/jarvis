import { readFileSync } from "node:fs";
import { describe, it, expect } from "vitest";
import { mount } from "@vue/test-utils";
import Message from "@/components/chat/Message.vue";
import { renderMarkdown } from "@/markdown";

/**
 * The break this guards: the reply body sets overflow-wrap:anywhere and table cells inherited
 * it, so a 9-column table split numbers and header words mid-word ("2,36,0" / "00",
 * "Amoun" / "t"). Cells must reset it, and single-token cells (numbers, dates, ids, one-word
 * headers) must be nowrap. Vitest does not apply scoped SFC CSS, so the rules are read from source.
 */
const TABLE = [
	"| Invoice | Customer | Due date | Days late | Amount | Outstanding | Sales person | Territory | Last reminder |",
	"|---|---|---|---|---|---|---|---|---|",
	"| ACC-SINV-2026-00031 | Sharma Electricals | 14-10-2026 | 66 | 2,36,000 | 2,36,000 | Rahul Verma | North | 02-12-2026 |",
].join("\n");

describe("markdown table cells never break inside a word or number", () => {
	const html = renderMarkdown(TABLE);
	const w = mount(Message, { props: { variant: "row", html } });

	it("marks one-token cells (header and body) nowrap and leaves spaced text wrappable", () => {
		const th = w.findAll("th");
		const td = w.findAll("td");
		const byText = (list, t) => list.find((c) => c.text() === t);
		for (const t of ["Invoice", "Amount", "Outstanding", "Territory"]) {
			expect(byText(th, t).classes()).toContain("jv-md-nw");
		}
		for (const t of ["ACC-SINV-2026-00031", "14-10-2026", "2,36,000", "66"]) {
			expect(byText(td, t).classes()).toContain("jv-md-nw");
		}
		expect(byText(th, "Days late").classes()).not.toContain("jv-md-nw");
		expect(byText(td, "Sharma Electricals").classes()).not.toContain("jv-md-nw");
	});

	it("resets overflow-wrap and word-break on cells and sets nowrap on the marked ones", () => {
		const src = readFileSync("src/components/chat/Message.vue", "utf8");
		expect(src).toMatch(
			/:deep\(\.jv-md-table th\),\s*\.jv-md-body\.jv-md :deep\(\.jv-md-table td\) {[^}]*overflow-wrap: normal;[^}]*word-break: normal;[^}]*tabular-nums/
		);
		expect(src).toMatch(/:deep\(\.jv-md-table \.jv-md-nw\) {\s*white-space: nowrap;/);
	});
});
