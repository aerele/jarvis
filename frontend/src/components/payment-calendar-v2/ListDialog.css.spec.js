import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";

// A variable path keeps Vite from turning `new URL("./x.css", import.meta.url)` into an asset URL.
const file = "./ListDialog.css";
const css = readFileSync(fileURLToPath(new URL(file, import.meta.url)), "utf8");

describe("list dialog styles", () => {
	it("keeps text off the low-contrast --pc-muted token (3.99:1 on white, below AA)", () => {
		expect(css).not.toMatch(/(^|[^-])color:\s*var\(--pc-muted\)/m);
	});

	it("never breaks a column header one letter per line", () => {
		const rule = css.match(/\.pcal-list-dialog thead th\s*\{[^}]*\}/s)?.[0] ?? "";
		expect(rule).toMatch(/white-space:\s*nowrap/);
		expect(rule).toMatch(/overflow-wrap:\s*normal/);
	});

	it("lets the permission banner grow to fit all its lines", () => {
		const rule = css.match(/\.pcal-list-dialog \.list-access\s*\{[^}]*\}/s)?.[0] ?? "";
		expect(rule).not.toMatch(/max-height|\bheight:|overflow/);
	});

	it("uses only design tokens for colour (no hex, rgb or hsl literals)", () => {
		expect(css).not.toMatch(/#[0-9a-f]{3,8}\b|\brgba?\(|\bhsla?\(/i);
	});

	it("caps the sticky first column, and keeps it readable, on a phone", () => {
		const rule = css.match(/:first-child:not\(\[colspan\]\)\s*\{[^}]*\}/s)?.[0] ?? "";
		expect(rule).toMatch(/max-width:/);
		expect(rule).toMatch(/min-width:/);
	});
});

describe("list dialog class names", () => {
	it("uses the pcal2- name for the table wrapper, so a v1 rule cannot reach it", () => {
		expect(css).not.toMatch(/\.table-wrap/);
		expect(css).toMatch(/\.pcal2-table-wrap/);
	});

	it("styles the error reference line", () => {
		expect(css).toMatch(/\.list-reference\s*\{/);
	});
});
