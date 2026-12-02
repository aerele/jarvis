import { describe, it, expect, vi } from "vitest";
import { mount } from "@vue/test-utils";

vi.mock("frappe-ui", async () => (await import("./frappeUiStubs.js")).stubs);

import { AVATAR_COLORS, AVATAR_SHAPES } from "@/lib/agentAvatar";
import AgentLookFields from "./AgentLookFields.vue";

const mountLook = (props = {}, slots = {}) => mount(AgentLookFields, { props, slots });

describe("AgentLookFields", () => {
	it("has four shape tiles and eight round colour swatches, and no dropdown", () => {
		const w = mountLook();
		expect(w.findAll("[data-shape]")).toHaveLength(4);
		expect(w.findAll("[data-color]")).toHaveLength(8);
		expect(w.find("select").exists()).toBe(false);
		expect(AVATAR_SHAPES).toHaveLength(4);
		expect(AVATAR_COLORS).toHaveLength(8);
		for (const c of w.findAll("[data-color]")) expect(c.classes()).toContain("!rounded-full");
	});

	it("shows each shape tile as the shape itself and outlines the chosen one", () => {
		const w = mountLook({ shape: "hexagon", color: "#16a34a" });
		for (const s of AVATAR_SHAPES) {
			const tile = w.find(`[data-shape='${s.value}']`);
			expect(tile.find(".agent-avatar").exists()).toBe(true);
			expect(tile.attributes("aria-pressed")).toBe(s.value === "hexagon" ? "true" : "false");
			expect(tile.attributes("aria-label")).toBe(s.label);
		}
		expect(w.find("[data-shape='hexagon'] .agent-avatar").attributes("style")).toContain(
			"58% 42% 52% 48% / 50% 46% 54% 50%"
		);
	});

	it("rings the chosen swatch", () => {
		const w = mountLook({ color: "#16a34a" });
		expect(w.find("[data-color='#16a34a']").classes()).toContain("ring-2");
		expect(w.find("[data-color='#2563eb']").classes()).not.toContain("ring-2");
		expect(w.find("[data-color='#16a34a']").attributes("aria-pressed")).toBe("true");
	});

	it("with no stored colour shows the neutral avatar and picks no swatch", () => {
		const w = mountLook();
		expect(w.find("[data-shape='circle']").attributes("aria-pressed")).toBe("true");
		for (const c of w.findAll("[data-color]")) {
			expect(c.attributes("aria-pressed")).toBe("false");
			expect(c.classes()).not.toContain("ring-2");
		}
		expect(w.find("[data-look-preview]").attributes("style")).toContain("#4b5563");
	});

	it("emits the pick from a tile and from a swatch", async () => {
		const w = mountLook();
		await w.find("[data-shape='star']").trigger("click");
		await w.find("[data-color='#db2777']").trigger("click");
		expect(w.emitted("update:shape")[0]).toEqual(["star"]);
		expect(w.emitted("update:color")[0]).toEqual(["#db2777"]);
	});

	it("shows a large live preview that follows the picks, above the slot", () => {
		const w = mountLook(
			{ shape: "square", color: "#7c3aed" },
			{ default: "<input class='name' />" }
		);
		const preview = w.find("[data-look-preview]");
		expect(preview.classes()).toContain("size-[72px]");
		expect(preview.attributes("style")).toContain("border-radius: 36%");
		expect(preview.attributes("style")).toContain("#7c3aed");
		const html = w.html();
		expect(html.indexOf("data-look-preview")).toBeLessThan(html.indexOf('class="name"'));
		expect(html.indexOf('class="name"')).toBeLessThan(html.indexOf("data-shapes"));
	});

	it("disables every choice when read only", async () => {
		const w = mountLook({ disabled: true });
		for (const b of w.findAll("[data-shape], [data-color]")) {
			expect(b.attributes("disabled")).toBeDefined();
		}
		await w.find("[data-shape='star']").trigger("click");
		expect(w.emitted("update:shape")).toBeFalsy();
	});
});
