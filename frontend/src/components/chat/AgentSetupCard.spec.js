import { describe, it, expect, vi } from "vitest";
import { mount } from "@vue/test-utils";

vi.mock("vue-router", () => ({ useRouter: () => ({ push: vi.fn() }) }));
vi.mock("@/api/agentsFramework", () => ({ getAgent: vi.fn() }));
vi.mock("@/pages/agents/components/AgentSetupDialog.vue", () => ({
	default: { props: ["modelValue", "door"], template: "<i class='dlg' :data-door='door' :data-open='modelValue' />" },
}));
vi.mock("frappe-ui", async () => (await import("@/pages/agents/components/frappeUiStubs.js")).stubs);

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
});
