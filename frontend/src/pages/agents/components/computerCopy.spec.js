import { describe, it, expect } from "vitest";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";

// The strings a person reads in the computer screens carry no technical word and no dash.
const FILES = [
	"AgentComputerSection.vue",
	"ComputerViewerDialog.vue",
	"ComputerActivityList.vue",
	"SiteLoginDialog.vue",
	"SavedLoginsList.vue",
	"../../../lib/computerActivity.js",
];
const FORBIDDEN = /\b(lease|pool|token|vnc|session|websocket|iframe|novnc)\b|[–—]/i;

// Visible text only: template text nodes, label/title/placeholder/message attributes and
// string literals of the copy table.
function visibleStrings(src) {
	const out = [];
	const tpl = src.includes("<template>")
		? src.slice(src.indexOf("<template>"), src.indexOf("<script"))
		: "";
	for (const m of tpl.matchAll(/>([^<>{}]+)</g)) out.push(m[1].trim());
	for (const m of tpl.matchAll(
		/\b(?:label|title|placeholder|message|aria-label|confirm-label)="([^"]+)"/g
	))
		out.push(m[1]);
	for (const m of src.matchAll(/(?:error|toast\.\w+)\(?\s*["'`]([^"'`]+)["'`]/g)) out.push(m[1]);
	for (const m of src.matchAll(/:\s*"([A-Z][^"]+)"/g)) out.push(m[1]);
	return out.filter(Boolean);
}

describe("computer screens copy", () => {
	for (const f of FILES) {
		it(`${f} shows no technical word or dash`, () => {
			const src = readFileSync(resolve(__dirname, f), "utf8");
			const strings = visibleStrings(src);
			expect(strings.length).toBeGreaterThan(0);
			for (const s of strings) expect(s, s).not.toMatch(FORBIDDEN);
		});
	}

	it("the sign-in card and its form read plainly", () => {
		const src = readFileSync(
			resolve(__dirname, "../../../components/PendingCard.vue"),
			"utf8"
		);
		const block = src.slice(
			src.indexOf("card.kind === 'login_request'"),
			src.indexOf(
				"everyday writes (Amendments 15)",
				src.indexOf("card.kind === 'login_request'")
			)
		);
		expect(block).toContain("private vault");
		expect(block).not.toMatch(FORBIDDEN);
	});
});
