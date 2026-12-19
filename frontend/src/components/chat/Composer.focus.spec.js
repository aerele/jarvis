import { describe, it, expect } from "vitest";
import { readFileSync } from "node:fs";
import path from "node:path";

const css = readFileSync(path.resolve(__dirname, "Composer.vue"), "utf8");

describe("Composer focus", () => {
	// Break: the accent focus goes back to the loud 3px 28% ring.
	it("accent focus: 55% border mix, 3px 8% halo and a 10px 10% glow, no 28% ring", () => {
		const rule = css.match(/\.jv-composer--accent:focus-within \{([^}]*)\}/)[1];
		expect(rule).toContain(
			"border-color: color-mix(in srgb, var(--agent-line) 55%, var(--border))"
		);
		expect(rule).toContain("0 0 0 3px color-mix(in srgb, var(--agent-line) 8%, transparent)");
		expect(rule).toContain(
			"0 2px 10px color-mix(in srgb, var(--agent-line) 10%, transparent)"
		);
		expect(rule).not.toContain("28%");
	});

	// Break: the plain composer's brand ring blinks up to 0.8 on focus, brighter than the accent one.
	it("plain composer focus holds the ring still and soft, same border and glow", () => {
		const ring = css.match(
			/\.jv-composer:not\(\.jv-composer--accent\):focus-within::after \{([^}]*)\}/
		)[1];
		expect(ring).toContain("opacity: 0.5");
		expect(ring).not.toContain("jv-comp-blink");
		const box = css.match(
			/\.jv-composer:not\(\.jv-composer--accent\):focus-within \{([^}]*)\}/
		)[1];
		expect(box).toContain("55%");
		expect(box).toContain("3px color-mix(in srgb, var(--brand-2) 8%");
	});
});
