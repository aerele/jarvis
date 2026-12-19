import { describe, it, expect } from "vitest";
import { readFileSync } from "node:fs";
import { renderMarkdown } from "@/markdown.js";

const table = (rows) => renderMarkdown(rows.join("\n"));
const doc = (html) => new DOMParser().parseFromString(html, "text/html");

describe("markdown tables", () => {
	it("right-aligns a number column, header included (a left-aligned amount column hides digit places)", () => {
		const d = doc(
			table([
				"| Item | Amount |",
				"|---|---|",
				"| A | 1,200.50 |",
				"| B | -30% |",
				"| C | |",
			])
		);
		const ths = [...d.querySelectorAll("th")];
		expect(ths[0].style.textAlign).toBe("left");
		expect(ths[1].style.textAlign).toBe("right");
		const tds = [...d.querySelectorAll("tbody tr")].map((r) => r.children[1].style.textAlign);
		expect(tds).toEqual(["right", "right", "right"]);
	});

	it("keeps a mixed column left-aligned (one text cell means it is not a number column)", () => {
		const d = doc(table(["| A | B |", "|---|---|", "| x | 10 |", "| y | n/a |"]));
		expect(d.querySelector("th:nth-child(2)").style.textAlign).toBe("left");
		expect(d.querySelector("td:nth-child(2)").style.textAlign).toBe("left");
	});

	it("marks status words with the right tone and leaves other words plain", () => {
		const d = doc(
			table([
				"| Name | Status |",
				"|---|---|",
				"| A | Overdue |",
				"| B | paid |",
				"| C | Draft |",
				"| D | Overdue soon |",
				"| E | Acme |",
			])
		);
		const cell = (n) => d.querySelectorAll("tbody tr")[n].children[1];
		expect(cell(0).querySelector(".jv-md-status-warn")).not.toBeNull();
		expect(cell(1).querySelector(".jv-md-status-ok")).not.toBeNull();
		expect(cell(2).querySelector(".jv-md-status-mute")).not.toBeNull();
		expect(cell(3).querySelector(".jv-md-status")).toBeNull();
		expect(cell(4).querySelector(".jv-md-status")).toBeNull();
	});

	it("keeps the record link class inside a cell so the quiet underline style applies", () => {
		const d = doc(table(["| Invoice |", "|---|", "| [SINV-1](/app/sales-invoice/SINV-1) |"]));
		expect(d.querySelector("td a.jv-md-link")).not.toBeNull();
	});
});

describe("reply without a box", () => {
	const css = readFileSync("src/components/chat/Message.vue", "utf8");
	const rule = css.match(/\.jv-reply-box \{([^}]*)\}/)[1];

	it("the reply box paints no background, border or radius (the answer sits on the page)", () => {
		expect(rule).toMatch(/background:\s*transparent/);
		expect(rule).toMatch(/border:\s*0/);
		expect(rule).toMatch(/border-radius:\s*0/);
		expect(rule).toMatch(/padding:\s*4px 0 0/);
	});

	it("record links have one style in prose and tables (C-19 B) and status tones use the theme tokens", () => {
		// Catches a table-only link override coming back.
		expect(css).not.toMatch(/jv-md-table \.jv-doclink/);
		expect(css).toMatch(
			/border-bottom:\s*1px dashed color-mix\(in srgb, var\(--cta\) 40%, transparent\)/
		);
		expect(css).toMatch(/jv-md-status-warn\)\s*\{\s*color:\s*var\(--amber\)/);
		expect(css).toMatch(/jv-md-status-ok\)\s*\{\s*color:\s*var\(--green\)/);
	});
});
