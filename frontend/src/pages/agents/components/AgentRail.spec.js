import { describe, it, expect, vi } from "vitest";
import { mount } from "@vue/test-utils";
import railSource from "./AgentRail.vue?raw";

vi.mock("frappe-ui", async () => (await import("./frappeUiStubs.js")).stubs);

import AgentRail from "./AgentRail.vue";

const agent = (name) => ({
	name,
	agent_name: `Agent ${name}`,
	avatar: { shape: "circle", color: "#2563eb" },
});

describe("AgentRail", () => {
	it("renders one avatar per agent", () => {
		const w = mount(AgentRail, { props: { agents: [agent("a"), agent("b"), agent("c")] } });
		expect(w.findAll(".agent-avatar")).toHaveLength(3);
	});

	it("selects an agent on click", async () => {
		const w = mount(AgentRail, { props: { agents: [agent("a"), agent("b")], selected: "a" } });
		await w.findAll("[data-agent]")[1].trigger("click");
		expect(w.emitted("select")[0]).toEqual(["b"]);
	});

	it("the plus button asks to create an agent", async () => {
		const w = mount(AgentRail, { props: { agents: [] } });
		await w.find("[data-icon='plus']").trigger("click");
		expect(w.emitted("create")).toHaveLength(1);
	});

	it("is an in-page list, not the app sidebar", () => {
		expect(railSource).not.toMatch(/AppSidebar/);
	});
});
