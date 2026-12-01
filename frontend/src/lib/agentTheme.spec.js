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

	it("every accent keeps at least 4.5:1 contrast with a white label", () => {
		for (const c of AVATAR_COLORS) {
			expect(contrastWithWhite(AGENT_ACCENTS[c.value]), c.label).toBeGreaterThanOrEqual(4.5);
		}
	});

	it("the avatar colours themselves are unchanged (stored on existing agents)", () => {
		expect(AVATAR_COLORS.map((c) => c.value)).toEqual([
			"#2563eb",
			"#16a34a",
			"#ea580c",
			"#dc2626",
			"#7c3aed",
			"#0d9488",
			"#db2777",
			"#4b5563",
		]);
	});

	it("matches a preset in any letter case, and nothing else", () => {
		expect(agentAccent("#2563EB")).toBe("#2563eb");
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
		expect(contrast(t.solid, surface), "solid vs surface (UI mark)").toBeGreaterThanOrEqual(3);
		expect(contrast(t.onSolid, t.solid), "label on solid").toBeGreaterThanOrEqual(4.5);
		expect(contrast(t.onSolid, t.hover), "label on hover").toBeGreaterThanOrEqual(4.5);
		expect(contrast(t.text, surface), "text vs surface").toBeGreaterThanOrEqual(4.5);
		expect(contrast(t.text, t.softBg), "text vs soft tint").toBeGreaterThanOrEqual(4.5);
	});

	it("keeps the light solid at the accent the send button already used", () => {
		for (const c of AVATAR_COLORS)
			expect(agentTokens(c.value, false).solid).toBe(AGENT_ACCENTS[c.value]);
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
