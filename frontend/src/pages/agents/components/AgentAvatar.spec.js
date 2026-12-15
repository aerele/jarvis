import fs from "node:fs";
import path from "node:path";
import { describe, it, expect } from "vitest";
import { mount } from "@vue/test-utils";
import AgentAvatar from "./AgentAvatar.vue";

const tile = (avatar, props = {}) => mount(AgentAvatar, { props: { avatar, ...props } });

describe("AgentAvatar", () => {
	it("is a glossy bubble with two white eyes, no spark and no letters", () => {
		const w = tile({ shape: "circle", color: "#16a34a" }, { name: "Sales bot" });
		expect(w.find("svg").exists()).toBe(false);
		expect(w.findAll(".agent-avatar-eye")).toHaveLength(2);
		expect(w.text()).toBe("");
		expect(w.attributes("aria-hidden")).toBe("true");
		const style = w.attributes("style");
		expect(style).toContain("radial-gradient");
		expect(style).toContain("linear-gradient(150deg");
		expect(style).toContain("#16a34a");
		expect(style).not.toContain("clip-path");
	});

	it("draws the four bubble shapes", () => {
		const radius = (shape) => tile({ shape, color: "#16a34a" }).attributes("style");
		expect(radius("circle")).toContain("border-radius: 50%");
		expect(radius("square")).toContain("border-radius: 36%");
		expect(radius("hexagon")).toContain("58% 42% 52% 48% / 50% 46% 54% 50%");
		expect(radius("star")).toContain("border-radius: 50% 50% 50% 14%");
	});

	it("falls back to a bubble and the default colour", () => {
		const w = tile({ shape: "blob", color: "red" });
		expect(w.attributes("style")).toContain("border-radius: 50%");
		expect(w.attributes("style")).toContain("#0d9488");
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

	it("is still by default, blinks when animated, looks around when thinking, smiles once when done", () => {
		const avatar = { shape: "circle", color: "#16a34a" };
		const calm = tile(avatar).classes();
		expect(calm).not.toContain("agent-avatar-animated");
		expect(calm).not.toContain("agent-avatar-thinking");
		expect(calm).not.toContain("agent-avatar-done");
		expect(tile(avatar, { animated: true }).classes()).toContain("agent-avatar-animated");
		expect(tile(avatar, { thinking: true }).classes()).toContain("agent-avatar-thinking");
		expect(tile(avatar, { done: true }).classes()).toContain("agent-avatar-done");
		// thinking wins over done
		const both = tile(avatar, { thinking: true, done: true }).classes();
		expect(both).toContain("agent-avatar-thinking");
		expect(both).not.toContain("agent-avatar-done");
		// a mood replaces the idle blink
		expect(tile(avatar, { animated: true, thinking: true }).classes()).not.toContain(
			"agent-avatar-animated"
		);
	});

	it("sets its font-size to its pixel size so the em lengths scale", () => {
		const avatar = { shape: "circle", color: "#16a34a" };
		expect(tile(avatar, { size: "xs" }).classes()).toContain("text-[20px]");
		expect(tile(avatar, { size: "xl" }).classes()).toContain("text-[72px]");
	});

	it("uses the brand mark's 3.4s cycle and stops all motion for reduced motion", () => {
		const src = fs.readFileSync(path.resolve(__dirname, "AgentAvatar.vue"), "utf8");
		expect(src).toMatch(
			/\.agent-avatar-thinking \.agent-avatar-eyes \{\s*animation: [\w-]+ 3\.4s/
		);
		expect(src).toMatch(/prefers-reduced-motion: reduce\)[\s\S]*animation: none/);
	});
});

describe("AgentAvatar sleeping", () => {
	it("closes the eyes for a turned-off agent and never blinks", () => {
		const w = tile({ shape: "circle", color: "#2563eb" }, { sleeping: true, animated: true });
		expect(w.classes()).toContain("agent-avatar-sleeping");
		expect(w.classes()).not.toContain("agent-avatar-animated");
	});

	it("a mood wins over sleeping", () => {
		const w = tile({ shape: "circle", color: "#2563eb" }, { sleeping: true, thinking: true });
		expect(w.classes()).toContain("agent-avatar-thinking");
		expect(w.classes()).not.toContain("agent-avatar-sleeping");
	});
});
