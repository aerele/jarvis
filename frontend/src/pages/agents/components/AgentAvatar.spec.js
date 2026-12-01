import fs from "node:fs";
import path from "node:path";
import { describe, it, expect } from "vitest";
import { mount } from "@vue/test-utils";
import { BRAND_STAR_PATH } from "@/lib/brand";
import AgentAvatar from "./AgentAvatar.vue";

const tile = (avatar, props = {}) => mount(AgentAvatar, { props: { avatar, ...props } });

describe("AgentAvatar", () => {
	it("is the white Jarvis spark on a coloured tile, with no letters", () => {
		const w = tile({ shape: "circle", color: "#16a34a" }, { name: "Sales bot" });
		expect(w.find("svg path").attributes("d")).toBe(BRAND_STAR_PATH);
		expect(w.find("svg").attributes("fill")).toBe("#fff");
		expect(w.text()).toBe("");
		const style = w.attributes("style");
		expect(style).toContain("linear-gradient(135deg");
		expect(style).toContain("#16a34a");
	});

	it("draws the four tile shapes", () => {
		expect(tile({ shape: "circle", color: "#16a34a" }).classes()).toContain("rounded-full");
		expect(tile({ shape: "square", color: "#16a34a" }).classes()).toContain("rounded-md");
		expect(tile({ shape: "hexagon", color: "#16a34a" }).attributes("style")).toContain(
			"clip-path"
		);
		expect(tile({ shape: "star", color: "#16a34a" }).attributes("style")).toContain(
			"clip-path"
		);
	});

	it("falls back to a circle and the default colour", () => {
		const w = tile({ shape: "blob", color: "red" });
		expect(w.classes()).toContain("rounded-full");
		expect(w.attributes("style")).toContain("#4b5563");
	});
});

describe("AgentAvatar sizes", () => {
	it("has an xs size for the page header and a 72px size for the panel head", () => {
		expect(tile({ shape: "circle", color: "#16a34a" }, { size: "xs" }).classes()).toContain(
			"size-5"
		);
		expect(tile({ shape: "circle", color: "#16a34a" }, { size: "xl" }).classes()).toContain(
			"size-[72px]"
		);
	});

	it("has a 28px chat size, the Jarvis mark's, for the spot beside an answer", () => {
		expect(tile({ shape: "hexagon", color: "#16a34a" }, { size: "chat" }).classes()).toContain(
			"size-7"
		);
	});

	it("is calm by default, breathes while thinking, glows once when done", () => {
		const avatar = { shape: "circle", color: "#16a34a" };
		expect(tile(avatar).classes()).not.toContain("agent-avatar-thinking");
		expect(tile(avatar, { thinking: true }).classes()).toContain("agent-avatar-thinking");
		expect(tile(avatar, { done: true }).classes()).toContain("agent-avatar-done");
		// thinking wins over done
		const both = tile(avatar, { thinking: true, done: true }).classes();
		expect(both).toContain("agent-avatar-thinking");
		expect(both).not.toContain("agent-avatar-done");
	});

	it("moves only the spark, on the brand mark's 3.4s cycle, and stops for reduced motion", () => {
		const src = fs.readFileSync(path.resolve(__dirname, "AgentAvatar.vue"), "utf8");
		expect(src).toMatch(
			/\.agent-avatar-thinking \.agent-avatar-spark \{\s*animation: [\w-]+ 3\.4s/
		);
		expect(src).toMatch(/prefers-reduced-motion: reduce\)[\s\S]*animation: none/);
	});
});
