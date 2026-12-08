import { describe, expect, it } from "vitest";
import fs from "node:fs";
import path from "node:path";

const read = (name) =>
	fs.readFileSync(path.resolve(__dirname, name), "utf8").replace(/\/\*[\s\S]*?\*\//g, "");
const FILES = {
	"CalendarGrid.css": read("CalendarGrid.css"),
	"CalendarDayCell.css": read("CalendarDayCell.css"),
};

// Top-level blocks as { prelude, body }; a block inside @container keeps its inner text in body.
function topLevel(css) {
	const blocks = [];
	let depth = 0;
	let start = 0;
	let prelude = "";
	for (let i = 0; i < css.length; i++) {
		if (css[i] === "{") {
			if (depth === 0) {
				prelude = css.slice(start, i).trim();
				start = i + 1;
			}
			depth++;
		} else if (css[i] === "}") {
			depth--;
			if (depth === 0) {
				blocks.push({ prelude, body: css.slice(start, i) });
				start = i + 1;
			}
		}
	}
	return blocks;
}
const PHONE_ONLY = /\.(?:day-summary|phone-caption|phone-key|net-short|mark)\b/;

describe("phone month grid CSS (AC-1, AC-2, AC-11)", () => {
	it("has no fixed minimum width on the weekday and week rows", () => {
		expect(FILES["CalendarGrid.css"]).not.toMatch(/min-width:\s*600px/);
	});
	it("draws no ellipsis anywhere in the grid or cell CSS (money is never cut)", () => {
		for (const css of Object.values(FILES)) expect(css).not.toMatch(/text-overflow/);
	});
	it("puts every phone-only rule inside the 540 or the 345 container block", () => {
		for (const [name, css] of Object.entries(FILES))
			for (const { prelude, body } of topLevel(css)) {
				if (prelude.startsWith("@container")) continue;
				for (const rule of topLevel(`${prelude}{${body}}`)) {
					const hidesOnly = /^\s*display:\s*none;\s*$/.test(rule.body);
					if (PHONE_ONLY.test(rule.prelude))
						expect(
							hidesOnly,
							`${name}: ${rule.prelude} outside a container block`
						).toBe(true);
				}
			}
	});
	it("steps the figure from 10 px to 9 px below a 316 px container", () => {
		const cell = FILES["CalendarDayCell.css"];
		const block = topLevel(cell).find((b) => b.prelude === "@container (max-width: 315px)");
		expect(block.body).toMatch(/\.net-short\s*{\s*font-size:\s*9px/);
		const phone = topLevel(cell).find((b) => b.prelude === "@container (max-width: 540px)");
		expect(phone.body).toMatch(/\.net-short\s*{[^}]*font-size:\s*10px/);
	});
	it("tightens the grid at 345 px: padding 4, gap 1, button padding 1", () => {
		const grid = topLevel(FILES["CalendarGrid.css"]).find(
			(b) => b.prelude === "@container (max-width: 345px)"
		);
		expect(grid.body).toMatch(/padding:\s*0 4px 4px/);
		expect(grid.body).toMatch(/gap:\s*1px/);
		const cell = topLevel(FILES["CalendarDayCell.css"]).find(
			(b) => b.prelude === "@container (max-width: 345px)"
		);
		expect(cell.body).toMatch(/\.day-trigger\s*{\s*padding:\s*1px/);
	});
	it("draws the selected edge as an inset shadow and the focus ring outward above its neighbours", () => {
		const phone = topLevel(FILES["CalendarDayCell.css"]).find(
			(b) => b.prelude === "@container (max-width: 540px)"
		).body;
		expect(phone).toMatch(
			/\.day\.selected\s*{[^}]*border:\s*1px solid var\(--cal-accent\)[^}]*box-shadow:\s*inset 0 0 0 1px var\(--cal-accent\)/
		);
		expect(phone).toMatch(
			/\.day-trigger:focus-visible\s*{[^}]*z-index:\s*1[^}]*outline:\s*2px solid var\(--pc-text\)/
		);
	});
	it("keeps the selected cell and the status shapes visible in forced colours", () => {
		const phone = topLevel(FILES["CalendarDayCell.css"]).find(
			(b) => b.prelude === "@container (max-width: 540px)"
		).body;
		const forced = phone.slice(phone.indexOf("@media (forced-colors: active)"));
		expect(forced).toMatch(/\.day\.selected\s*{[^}]*outline:\s*3px solid Highlight/);
		expect(forced).toMatch(
			/\.mark\.unpaid\s*{[^}]*forced-color-adjust:\s*none[^}]*border:\s*1px solid CanvasText/
		);
		expect(forced).toMatch(/\.mark\.settled\s*{\s*background:\s*CanvasText/);
		expect(forced).toMatch(
			/\.mark\.partial\s*{\s*background:\s*linear-gradient\(90deg, CanvasText 50%/
		);
	});
	it("keeps a date number inside the content box on a phone (no negative margin)", () => {
		const phone = topLevel(FILES["CalendarDayCell.css"]).find(
			(b) => b.prelude === "@container (max-width: 540px)"
		).body;
		expect(phone).toMatch(/\.date-number\s*{\s*margin-left:\s*0/);
	});
});
