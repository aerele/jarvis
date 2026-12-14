import { readFileSync, readdirSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";

const here = (path) => fileURLToPath(new URL(path, import.meta.url));
const read = (path) => readFileSync(here(path), "utf8");
const strip = (css) => css.replace(/\/\*[\s\S]*?\*\//g, "");
const classes = (css) =>
	new Set([...strip(css).matchAll(/\.([A-Za-z_][\w-]*)/g)].map((match) => match[1]));
const rule = (css, selector) =>
	[...strip(css).matchAll(/([^{}]+)\{([^{}]*)\}/g)].find(
		([, name]) => name.trim().replace(/\s+/g, " ") === selector
	)?.[2] ?? "";

const page = read("./paymentCalendarV2.css");
const tokens = read("../payment-calendar/tokens.css");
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
	it("displays the month scroll cue just below the grid minimum width", () => {
		const gridWidth = Number(
			rule(page, ".pcal-v2 .pcal2-cal-grid").match(/min-width:\s*(\d+)px/)[1]
		);
		const [, hintWidth] = page.match(
			/@container cal \(max-width: ([\d.]+)px\)\s*\{\s*\.pcal-v2 \.pcal2-month-scroll-hint\s*\{\s*display: block;/
		);
		expect(rule(page, ".pcal-v2 .pcal2-month-scroll-hint")).toContain("display: none;");
		expect(Number(hintWidth)).toBeCloseTo(gridWidth - 0.02);
	});

	it("gives each v2-only page class the pcal2- prefix", () => {
		const loose = [...classes(page)].filter(
			(name) =>
				!name.startsWith("pcal2-") && !SHARED.has(name) && name !== "pcal-list-overlay"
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

	it("sets a weight on the error heading", () => {
		expect(page).toMatch(/\.pcal-v2 \.pcal2-err-panel h2 \{[^}]*font-weight:/);
	});

	it("resets the browser styles on the company fieldset", () => {
		const declarations = rule(page, ".pcal-v2 :where(fieldset).pcal2-filter");
		for (const property of ["border", "margin", "padding", "min-inline-size"]) {
			expect(declarations).toContain(`${property}: 0;`);
		}
	});

	it("uses warning ink for the headline figure when the card is amber", () => {
		const selector = '.pcal-v2 .pcal2-headline-card[data-state="amber"] .pcal2-headline-value';
		expect(rule(page, selector)).toContain("color: var(--pc-warning-ink);");
	});

	it("uses seven columns on wide calendars and one column at 900px", () => {
		const week = ".pcal-v2 .pcal2-week-grid";
		const narrow = page.match(/@container cal \(max-width: 900px\) \{([^]*?)^\}/m)?.[1] ?? "";
		expect(rule(page, week)).toContain("grid-template-columns: repeat(7, minmax(0, 1fr));");
		expect(rule(narrow, week)).toContain("grid-template-columns: minmax(0, 1fr);");
	});

	it("keeps the crumbs inside the page header", () => {
		expect(page).toMatch(/\.pcal2-crumbs \{[^}]*max-width:\s*calc\(100vw - 6\.5rem\)/);
	});
});

describe("Payment Calendar v2 motion", () => {
	const reducedMotion =
		page.match(/@media \(prefers-reduced-motion: reduce\) \{([^]*?)^\}/m)?.[1] ?? "";
	const controls = [
		".pcal-v2 :is(.pcal2-day, .pcal2-headline-card, .pcal2-metric-state)",
		".pcal-v2 .pcal2-segmented button",
		".pcal-v2 .pcal2-headline-card::before",
	].join(", ");
	const figures = [
		".pcal-v2 :is(.pcal2-cal-grid, .pcal2-week-grid, .pcal2-headline-value, .pcal2-headline-breakdown)",
		".pcal-v2 .pcal2-cal .pcal2-table-wrap",
	].join(", ");

	it("defines one interaction duration for the page and the teleported list", () => {
		const roots = rule(page, ".pcal-v2.pcal-root, .pcal-list-overlay");
		const duration = roots.match(/--pcal2-motion:\s*(\d+)ms;/)?.[1];
		expect(Number(duration)).toBeLessThanOrEqual(200);
		expect(page.match(/--pcal2-motion:/g)).toHaveLength(1);
	});

	it("transitions only colour and shadow on controls and headline cards", () => {
		const declarations = rule(page, controls);
		expect(declarations).toContain(
			"transition-property: background-color, border-color, box-shadow, color;"
		);
		expect(declarations).toContain("transition-duration: var(--pcal2-motion);");
		expect(declarations).toContain("transition-timing-function: ease-out;");
	});

	it("fades the calendar and headline data using only opacity", () => {
		const declarations = rule(page, figures);
		expect(declarations).toContain("opacity: var(--pcal2-data-opacity, 1);");
		expect(rule(page, ".pcal-v2 .pcal2-calendar-column.pcal2-updating")).toContain(
			"--pcal2-data-opacity: var(--pcal2-fade-floor);"
		);
		expect(declarations).toContain("transition: opacity 180ms ease-out;");
		expect(declarations).toContain("animation: var(--pcal2-data-fade, none) 180ms ease-out;");
		for (const name of ["pcal-v2-data-in", "pcal-v2-data-in-again"]) {
			expect(page).toMatch(
				new RegExp(
					`@keyframes ${name}\\s*\\{\\s*from\\s*\\{\\s*opacity: var\\(--pcal2-fade-floor\\);\\s*\\}\\s*\\}`
				)
			);
		}
	});

	it("turns off control transitions and data fades for reduced motion", () => {
		expect(rule(reducedMotion, controls)).toContain("transition: none;");
		const declarations = rule(reducedMotion, figures);
		expect(declarations).toContain("transition: none;");
		expect(declarations).toContain("animation: none;");
	});

	it("runs one skeleton wave on the grid overlay and stops it for reduced motion", () => {
		const wave = [
			".pcal-v2 .pcal2-skeleton-grid::after",
			'.pcal-v2 .pcal2-headline-card[aria-hidden="true"]::after',
		].join(", ");
		expect(rule(page, wave)).toContain(
			"animation: pcal-v2-skeleton-wave 1.6s linear infinite;"
		);
		expect(page.match(/animation: pcal-v2-skeleton-wave/g)).toHaveLength(1);
		expect(
			rule(reducedMotion, ".pcal-v2 :is(.pcal2-sheet, .pcal2-sk, .pcal2-btn svg), " + wave)
		).toContain("animation: none;");
	});
});

describe("Payment Calendar v2 skeleton", () => {
	it("reserves the same minimum height for loaded and skeleton week headings", () => {
		expect(rule(page, ".pcal-v2 .pcal2-day-week .pcal2-day-heading")).toContain(
			"min-height: 24px;"
		);
	});

	it("keeps the calendar and day box dimensions for the skeleton", () => {
		expect(rule(page, ".pcal-v2 .pcal2-cal-grid")).toContain(
			"grid-template-columns: repeat(7, minmax(0, 1fr));"
		);
		const days = rule(page, ".pcal-v2 .pcal2-day");
		expect(days).toContain("grid-template-rows:");
		expect(days).toContain("padding:");
		for (const selector of [".pcal2-skeleton-day", ".pcal2-skeleton-grid"]) {
			const declarations = rule(page, ".pcal-v2 " + selector);
			expect(declarations).not.toBe("");
			expect(declarations).not.toMatch(/grid-template|padding|gap|(?:width|height)\s*:/);
		}
	});
});

describe("Payment Calendar v2 figure contrast", () => {
	const inks = [
		"--pc-in-ink",
		"--pc-out-ink",
		"--pc-in-label",
		"--pc-out-label",
		"--pc-net-pos-ink",
		"--pc-net-neg-ink",
		"--pc-text-2",
	];
	const backgrounds = [
		"--pc-card",
		"--pc-surface-2",
		"--pc-positive-bg",
		"--pc-negative-bg",
		"--pc-caution-bg",
		"--pc-hover",
	];
	const figureColours = [
		...inks.flatMap((ink) => backgrounds.map((background) => [ink, background])),
		["--pc-warning-ink", "--pc-card"],
	];
	const fadeRule = rule(page, ".pcal-v2.pcal-root");
	const minOpacity = Number(fadeRule.match(/--pcal2-fade-floor:\s*([\d.]+);/)?.[1]);

	it.each([
		["light", ".pcal-root, .pcal-overlay"],
		["dark", '[data-theme="dark"] .pcal-root, [data-theme="dark"] .pcal-overlay'],
	])("meets WCAG AA in %s mode on every figure background", (theme, selector) => {
		const palette = Object.fromEntries(
			[
				...rule(tokens, selector).matchAll(
					/(--pc-[\w-]+):\s*(#[\da-f]{6}|#[\da-f]{3});/gi
				),
			].map(([, name, value]) => [name, rgb(value)])
		);
		expect(minOpacity).toBeGreaterThanOrEqual(0.85);
		expect(minOpacity).toBeLessThanOrEqual(1);
		for (const [ink, background] of figureColours) {
			for (const opacity of [1, minOpacity]) {
				const fg = blend(palette[ink], palette["--pc-card"], opacity);
				const bg = blend(palette[background], palette["--pc-card"], opacity);
				expect(
					contrast(fg, bg),
					`${theme}: ${ink} on ${background} at opacity ${opacity}`
				).toBeGreaterThanOrEqual(4.5);
			}
		}
	});
});

function rgb(hex) {
	const digits = hex.slice(1);
	const channels =
		digits.length === 3 ? [...digits].map((digit) => digit + digit) : digits.match(/../g);
	return channels.map((channel) => Number.parseInt(channel, 16) / 255);
}

function blend(colour, backdrop, opacity) {
	return colour.map((channel, index) => channel * opacity + backdrop[index] * (1 - opacity));
}

function luminance(colour) {
	const [red, green, blue] = colour.map((channel) =>
		channel <= 0.04045 ? channel / 12.92 : ((channel + 0.055) / 1.055) ** 2.4
	);
	return 0.2126 * red + 0.7152 * green + 0.0722 * blue;
}

function contrast(foreground, background) {
	const light = luminance(foreground);
	const dark = luminance(background);
	return (Math.max(light, dark) + 0.05) / (Math.min(light, dark) + 0.05);
}
