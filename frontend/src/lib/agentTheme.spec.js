import { describe, it, expect } from "vitest";
import { AVATAR_COLORS } from "./agentAvatar";
import { AGENT_ACCENTS, agentAccent, agentThemeVars, contrastWithWhite } from "./agentTheme";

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
