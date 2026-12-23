import { describe, it, expect, vi } from "vitest";
import { flushPromises, mount } from "@vue/test-utils";

vi.mock("vue-router", () => ({ useRouter: () => ({ push: vi.fn() }) }));
vi.mock("@/api/agentsFramework", () => ({
	getAgent: vi.fn(async () => ({ agent_name: "Bill helper" })),
}));
vi.mock("@/pages/agents/components/AgentSetupDialog.vue", () => ({
	default: {
		props: ["modelValue", "door", "job"],
		emits: ["created"],
		template:
			"<i class='dlg' :data-door='door' :data-job='job' :data-open='modelValue' @click=\"$emit('created', 'UA-7', { added: true, routines: 2 })\" />",
	},
}));
vi.mock(
	"frappe-ui",
	async () => (await import("@/pages/agents/components/frappeUiStubs.js")).stubs
);

import AgentSetupCard from "./AgentSetupCard.vue";

describe("agent setup card in chat", () => {
	it("opens the setup dialog with door chat", async () => {
		const w = mount(AgentSetupCard);
		expect(w.find(".dlg").exists()).toBe(false);
		await w.find("[data-label='Open agent setup']").trigger("click");
		const d = w.find(".dlg");
		expect(d.attributes("data-door")).toBe("chat");
		expect(d.attributes("data-open")).toBe("true");
	});

	it("from Jarvis: one line and a Set up an agent button that opens the dialog with the person's words", async () => {
		const w = mount(AgentSetupCard, {
			props: { handoff: { key: "k", job: "I chase invoices", atCap: false, max: 5 } },
		});
		expect(w.find("[data-handoff-line]").text()).toBe(
			"Set up your agent in a few short steps."
		);
		await w.find("[data-label='Set up an agent']").trigger("click");
		expect(w.find(".dlg").attributes("data-open")).toBe("true");
		expect(w.find(".dlg").attributes("data-job")).toBe("I chase invoices");
	});

	it("at 5 of 5 agents it says so and the button still opens setup", async () => {
		const w = mount(AgentSetupCard, {
			props: { handoff: { key: "k", job: "", atCap: true, max: 5 } },
		});
		expect(w.find("[data-handoff-line]").text()).toBe(
			"You have 5 agents, the most allowed. Delete one first, or add this work to one of them."
		);
		await w.find("[data-label='Set up an agent']").trigger("click");
		expect(w.find(".dlg").attributes("data-open")).toBe("true");
	});

	it("says how many routines were added to an agent she already had", async () => {
		const w = mount(AgentSetupCard, { props: { autoOpen: true } });
		await flushPromises();
		await w.find(".dlg").trigger("click");
		await flushPromises();
		const text = w.find("[data-agent-setup-done]").text();
		expect(text).toContain(
			"Bill helper has 2 new routines. Try them from its routines, then switch them on."
		);
		expect(text).not.toContain("draft");
	});
});
