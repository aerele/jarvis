import { describe, it, expect } from "vitest";
import { AVATAR_COLORS } from "./agentAvatar";
import {
	AGENT_ACCENTS,
	SURFACE,
	agentAccent,
	agentThemeVars,
	agentTokens,
	contrast,
	contrastWithWhite,
} from "./agentTheme";

describe("agent accent", () => {
	it("has an accent for each of the 8 presets and no other colour", () => {
		expect(Object.keys(AGENT_ACCENTS).sort()).toEqual(
			AVATAR_COLORS.map((c) => c.value).sort()
		);
	});

	it("every send fill keeps 4.5:1 with its arrow, and only Coral needs a dark one", () => {
		for (const c of AVATAR_COLORS) {
			const t = agentTokens(c.value);
			expect(contrast(t.solid, t.onSolid), c.label).toBeGreaterThanOrEqual(4.5);
			expect(t.onSolid === "#ffffff", c.label).toBe(c.label !== "Coral");
		}
		expect(contrastWithWhite(AGENT_ACCENTS["#f0765a"])).toBeLessThan(4.5);
	});

	it("the avatar colours themselves are unchanged (stored on existing agents)", () => {
		expect(AVATAR_COLORS.map((c) => c.label)).toEqual([
			"Teal",
			"Violet",
			"Pink",
			"Coral",
			"Olive",
			"Plum",
			"Sand",
			"Slate",
		]);
		expect(AVATAR_COLORS.map((c) => c.value)).toEqual([
			"#0d9488",
			"#7c3aed",
			"#db2777",
			"#f0765a",
			"#6b7a1f",
			"#a24c9a",
			"#b08a5a",
			"#4b5563",
		]);
		for (const gone of ["#2563eb", "#16a34a", "#ea580c", "#dc2626"])
			expect(agentAccent(gone), gone).toBe("");
	});

	it("matches a preset in any letter case, and nothing else", () => {
		expect(agentAccent("#7C3AED")).toBe("#7c3aed");
		expect(agentAccent("")).toBe("");
		expect(agentAccent(null)).toBe("");
		expect(agentAccent("#123456")).toBe("");
		expect(agentAccent("blue")).toBe("");
	});

	it("gives CSS variables for a preset, the soft tint mixed with the theme surface", () => {
		const v = agentThemeVars("#7c3aed");
		expect(v["--agent-accent"]).toBe("#7c3aed");
		expect(v["--agent-accent-soft"]).toBe(
			"color-mix(in srgb, #7c3aed 9%, var(--surface, #fff))"
		);
	});

	it("gives no variables for an empty or non-preset colour", () => {
		expect(agentThemeVars("")).toBeNull();
		expect(agentThemeVars(undefined)).toBeNull();
		expect(agentThemeVars("#abcdef")).toBeNull();
	});
});

// The pairs the agent's chat uses, for every preset in both themes. Text 4.5:1, a UI mark 3:1.
describe("agent chat tokens, contrast", () => {
	const table = [];
	for (const dark of [false, true]) {
		for (const c of AVATAR_COLORS) {
			const surface = dark ? SURFACE.dark : SURFACE.light;
			const t = agentTokens(c.value, dark);
			table.push({ name: `${c.label} ${dark ? "dark" : "light"}`, t, surface });
		}
	}

	it("covers 8 presets in 2 themes", () => {
		expect(table).toHaveLength(16);
	});

	it.each(table)("$name: every pair reaches WCAG AA", ({ t, surface }) => {
		expect(contrast(t.line, surface), "border vs surface (UI mark)").toBeGreaterThanOrEqual(3);
		expect(contrast(t.onSolid, t.solid), "label on solid").toBeGreaterThanOrEqual(4.5);
		expect(contrast(t.onSolid, t.hover), "label on hover").toBeGreaterThanOrEqual(4.5);
		expect(contrast(t.text, surface), "text vs surface").toBeGreaterThanOrEqual(4.5);
		expect(contrast(t.text, t.softBg), "text vs soft tint").toBeGreaterThanOrEqual(4.5);
	});

	it("paints the Send fill from the design table in both themes", () => {
		for (const c of AVATAR_COLORS)
			for (const dark of [false, true])
				expect(agentTokens(c.value, dark).solid, c.label).toBe(AGENT_ACCENTS[c.value]);
		expect(AGENT_ACCENTS["#0d9488"]).toBe("#0c857a");
		expect(AGENT_ACCENTS["#b08a5a"]).toBe("#90714a");
	});

	it("gives the bubble, bubble line and composer line tokens, with the Slate special case", () => {
		const teal = agentThemeVars("#0d9488", false);
		expect(teal["--agent-bubble"]).toBe(
			"color-mix(in srgb, #0d9488 11%, var(--surface, #fff))"
		);
		expect(teal["--agent-bubble-line"]).toBe(
			"color-mix(in srgb, #0d9488 26%, var(--surface, #fff))"
		);
		expect(teal["--agent-line"]).toBe("#0d9488");
		const violetDark = agentThemeVars("#7c3aed", true);
		expect(violetDark["--agent-bubble"]).toContain("#7c3aed 20%");
		expect(violetDark["--agent-bubble-line"]).toContain("#7c3aed 38%");
		expect(violetDark["--agent-line"]).toBe("#9b69f1");
		expect(agentThemeVars("#4b5563", false)["--agent-bubble"]).toContain("#4b5563 18%");
		expect(agentThemeVars("#4b5563", false)["--agent-bubble-line"]).toContain("#4b5563 45%");
		expect(agentThemeVars("#4b5563", true)["--agent-bubble"]).toContain("#4b5563 30%");
		expect(agentThemeVars("#4b5563", true)["--agent-bubble-line"]).toContain("#4b5563 55%");
		expect(agentThemeVars("#f0765a", false)["--agent-on-accent"]).toBe("#1c1c22");
	});

	it("overrides the Jarvis tokens the chat reads, with a gradient set explicitly", () => {
		const v = agentThemeVars("#7c3aed", true);
		for (const k of ["--brand-1", "--brand-2", "--brand-grad", "--link", "--focus-ring"])
			expect(v[k], k).toBeTruthy();
		expect(v["--brand-grad"]).toContain("linear-gradient(135deg");
		expect(v["--brand-2"]).toBe(v["--agent-accent-text"]);
		expect(v["--agent-on-accent"]).toMatch(/^#[0-9a-f]{6}$/);
	});

	it("returns nothing for a colour that is not a preset", () => {
		expect(agentTokens("#abcdef", true)).toBeNull();
		expect(agentThemeVars("#abcdef", true)).toBeNull();
	});
});
