import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";

// A variable path keeps Vite from turning `new URL("./x.css", import.meta.url)` into an asset URL.
const file = "./ListDialog.css";
const css = readFileSync(fileURLToPath(new URL(file, import.meta.url)), "utf8");
const surface = /(?:^|\n)\s*\.pcal-list-dialog\s*\{([^}]*)\}/;
const currency = /\.pcal-list-dialog \.list-actions \.list-segmented button\s*\{([^}]*)\}/;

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

	it("keeps table messages within the visible width when the table scrolls", () => {
		const wrap = css.match(/\.pcal-list-dialog \.pcal2-table-wrap\s*\{([^}]*)\}/)?.[1];
		const cell = css.match(/\.pcal-list-dialog \.list-empty-cell\s*\{([^}]*)\}/)?.[1];
		const message = css.match(/\.pcal-list-dialog \.list-empty\s*\{([^}]*)\}/)?.[1];
		expect(wrap).toContain("container-type: inline-size;");
		// The table must still scroll sideways on a phone.
		expect(wrap).toContain("overflow: auto;");
		expect(wrap).not.toMatch(/overflow(-x)?:\s*(hidden|clip)/);
		expect(cell).toContain("padding: 0;");
		expect(message).toContain("position: sticky;");
		expect(message).toContain("inset-inline-start: 0;");
		expect(message).toContain("box-sizing: border-box;");
		expect(message).toContain("max-inline-size: 100cqi;");
		expect(message).toContain("white-space: normal;");
		expect(message).toContain("overflow-wrap: anywhere;");
	});

	it("shows voucher numbers and party names on one line with an ellipsis", () => {
		const rule = css.match(/\.pcal-list-dialog \.list-truncate\s*\{[^}]*\}/s)?.[0] ?? "";
		expect(rule).toContain("display: block;");
		expect(rule).toContain("overflow: hidden;");
		expect(rule).toContain("text-overflow: ellipsis;");
		expect(rule).toContain("white-space: nowrap;");
		expect(css).toMatch(
			/td:first-child > \.list-truncate\s*\{\s*max-width: min\(12rem, 42vw\);/
		);
		expect(css).toMatch(/td:nth-child\(2\) > \.list-truncate\s*\{\s*max-width: 13rem;/);
	});

	it("keeps numbers right-aligned on one line", () => {
		const rule = css.match(/\.pcal-list-dialog \.number\s*\{[^}]*\}/s)?.[0] ?? "";
		expect(rule).toContain("text-align: right;");
		expect(rule).toContain("white-space: nowrap;");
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

describe("list dialog motion", () => {
	it("transitions only colour and shadow on the Currency buttons", () => {
		const rule = css.match(currency)?.[1] ?? "";
		expect(rule).toContain(
			"transition-property: background-color, border-color, box-shadow, color;"
		);
		expect(rule).toContain("transition-duration: var(--pcal2-motion);");
		expect(rule).toContain("transition-timing-function: ease-out;");
	});

	it("opens the dialog surface with a short opacity and scale animation", () => {
		expect(css.match(surface)?.[1] ?? "").toContain(
			"animation: pcal-v2-list-in 160ms ease-out;"
		);
		expect(css).toMatch(
			/@keyframes pcal-v2-list-in\s*\{\s*from\s*\{\s*opacity: 0;\s*transform: scale\(0\.98\);\s*\}\s*to\s*\{\s*opacity: 1;\s*transform: scale\(1\);\s*\}\s*\}/
		);
	});

	it("turns off the Currency transition and dialog animation for reduced motion", () => {
		const reduced = css.match(/@media \(prefers-reduced-motion: reduce\) \{([^]*?)^\}/m)?.[1];
		expect(reduced?.match(surface)?.[1] ?? "").toContain("animation: none;");
		expect(reduced?.match(currency)?.[1] ?? "").toContain("transition: none;");
	});
});
