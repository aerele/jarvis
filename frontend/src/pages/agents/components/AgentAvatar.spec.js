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
});
