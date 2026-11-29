import { describe, it, expect, vi } from "vitest";
import { mount } from "@vue/test-utils";

vi.mock("frappe-ui", async () => (await import("./frappeUiStubs.js")).stubs);

import AgentComputerSection from "./AgentComputerSection.vue";

const mountSection = () =>
	mount(AgentComputerSection, { props: { agent: { name: "UA-1", agent_name: "Sales bot" } } });

describe("AgentComputerSection", () => {
	it("is one card row with the agent's computer, a muted line and a Coming soon badge", () => {
		const w = mountSection();
		expect(w.find("h3").text()).toBe("Computer");
		expect(w.text()).toContain("Sales bot's computer");
		expect(w.text()).toContain("Not set up yet");
		expect(w.find(".badge").text()).toBe("Coming soon");
		expect(w.text()).toContain("A browser this agent can use for you.");
	});

	it("has no switch, no button and nothing to click", () => {
		const w = mountSection();
		expect(w.find("input").exists()).toBe(false);
		expect(w.find("button").exists()).toBe(false);
		expect(w.find("a").exists()).toBe(false);
	});

	it("says nothing with a dash and shows no id", () => {
		const w = mountSection();
		expect(w.text()).not.toMatch(/[–—]|UA-1|openclaw/i);
	});
});
