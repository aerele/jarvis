import { describe, it, expect, vi } from "vitest";
import { mount } from "@vue/test-utils";

vi.mock(
	"frappe-ui",
	async () => (await import("@/pages/agents/components/frappeUiStubs.js")).stubs
);
import AgentGreeting from "./AgentGreeting.vue";

const mountIt = (props = {}) =>
	mount(AgentGreeting, {
		props: {
			avatar: { shape: "circle", color: "#2563eb" },
			name: "Sales bot",
			job: "Chase overdue invoices.",
			...props,
		},
	});

describe("AgentGreeting", () => {
	it("greets by name with the avatar and the job line", () => {
		const w = mountIt();
		expect(w.find(".agent-avatar").exists()).toBe(true);
		expect(w.find("h2").text()).toBe("Hello. I am Sales bot.");
		expect(w.text()).toContain("Chase overdue invoices.");
	});

	it("has three suggestions that are handed up, never sent", async () => {
		const w = mountIt();
		const labels = w.findAll("button").map((b) => b.attributes("data-label"));
		expect(labels).toEqual([
			"What can you do for me?",
			"Show me what needs my attention.",
			"Help me add a routine to this agent.",
		]);
		await w.findAll("button")[2].trigger("click");
		expect(w.emitted("pick")[0]).toEqual(["Help me add a routine to this agent."]);
	});

	it("leaves out the job line when the brief is empty, and the suggestions when locked", () => {
		const w = mountIt({ job: "", locked: true });
		expect(w.find("p").exists()).toBe(false);
		expect(w.findAll("button")).toHaveLength(0);
	});
});
