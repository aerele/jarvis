import { readFileSync, readdirSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";

const here = (path) => fileURLToPath(new URL(path, import.meta.url));
const read = (path) => readFileSync(here(path), "utf8");
const strip = (css) => css.replace(/\/\*[\s\S]*?\*\//g, "");
const classes = (css) =>
	new Set([...strip(css).matchAll(/\.([A-Za-z_][\w-]*)/g)].map((match) => match[1]));

const page = read("./paymentCalendarV2.css");
const list = read("../../components/payment-calendar-v2/ListDialog.css");
const v1 = readdirSync(here("../payment-calendar/"))
	.filter((name) => name.endsWith(".css"))
	.map((name) => read("../payment-calendar/" + name))
	.join("\n");
const BACK_TO_CHAT = ["pcal-back-row", "pcal-back", "pcal-text-button"];
const SHARED = new Set([
	"pcal-v2",
	"pcal-root",
	"pcal-overlay",
	"pcal-v2-list-notice",
	...BACK_TO_CHAT,
]);

describe("Payment Calendar v2 styles", () => {
	it("gives each v2-only page class the pcal2- prefix", () => {
		const loose = [...classes(page)].filter(
			(name) => !name.startsWith("pcal2-") && !SHARED.has(name)
		);
		expect(loose).toEqual([]);
	});

	it("shares only the named root, overlay and Back to chat classes with v1", () => {
		const old = classes(v1);
		const clash = [...classes(page), ...classes(list)].filter(
			(name) => old.has(name) && !SHARED.has(name)
		);
		expect(clash).toEqual([]);
	});

	it("scopes the Back to chat styles to the v2 page", () => {
		for (const name of BACK_TO_CHAT) {
			const rules = strip(page).match(new RegExp(`^.*\\.${name} \\{`, "gm"));
			expect(rules).toEqual([`.pcal-v2 .${name} {`]);
		}
	});

	it("keeps every line under 200 characters", () => {
		const long = page.split("\n").filter((line) => line.length > 200);
		expect(long).toEqual([]);
	});

	it("has one rule for each selector that was once overridden later in the file", () => {
		for (const selector of [
			".pcal2-main",
			".pcal2-orow",
			".pcal2-heading-tools",
			".pcal2-progress",
		]) {
			const rules = page.match(new RegExp("^\\.pcal-v2 \\" + selector + " \\{", "gm")) ?? [];
			expect(rules, selector).toHaveLength(1);
		}
	});

	it("never uses the low-contrast --pc-muted token for text", () => {
		expect(page).not.toContain("--pc-muted");
	});

	it("sets a weight on the error heading and a column for the week figures", () => {
		expect(page).toMatch(/\.pcal-v2 \.pcal2-err-panel h2 \{[^}]*font-weight:/);
		expect(page).toMatch(/\.pcal2-wday \.pcal2-week-figure \{[^}]*flex-direction:\s*column/);
	});

	it("keeps the crumbs inside the page header", () => {
		expect(page).toMatch(/\.pcal2-crumbs \{[^}]*max-width:\s*calc\(100vw - 6\.5rem\)/);
	});
});
