import { describe, it, expect, vi, beforeEach } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";

const api = vi.hoisted(() => ({
	startChannelLink: vi.fn(),
	unlinkChannel: vi.fn(),
	getAgent: vi.fn(),
}));
vi.mock("@/api/agentsFramework", () => api);
vi.mock("frappe-ui", async () => (await import("./frappeUiStubs.js")).stubs);

import AgentTelegramSection from "./AgentTelegramSection.vue";

const mountRow = (linked = false) =>
	mount(AgentTelegramSection, { props: { agent: { name: "UA-1", telegram: { linked } } } });

beforeEach(() => {
	Object.values(api).forEach((f) => f.mockReset());
});

describe("AgentTelegramSection row", () => {
	it("is a row with a blue Telegram mark, the title and its state", () => {
		const w = mountRow(false);
		expect(w.find("[data-section='telegram']").exists()).toBe(true);
		expect(w.find("[data-telegram-mark]").attributes("style")).toContain("rgb(34, 158, 217)");
		expect(w.find("[data-telegram-mark] i").attributes("aria-label")).toBe("Telegram");
		expect(w.text()).toContain("Telegram");
		expect(w.text()).toContain("Not linked");
		expect(w.find("[data-label='Link Telegram']").exists()).toBe(true);
		expect(w.find("[data-label='More']").exists()).toBe(false);
	});

	it("linked: says Linked and offers Unlink Telegram in a More menu", async () => {
		api.unlinkChannel.mockResolvedValue({});
		const w = mountRow(true);
		expect(w.text()).toContain("Linked");
		await w.find(".dropdown-trigger").trigger("click");
		await w.find("[data-option='Unlink Telegram']").trigger("click");
		await flushPromises();
		expect(api.unlinkChannel).toHaveBeenCalledWith("UA-1");
		expect(w.text()).toContain("Not linked");
	});

	it("Link shows the /link code with a Copy button", async () => {
		api.startChannelLink.mockResolvedValue({ code: "ABC123", bot_username: "jarvis_bot" });
		const writeText = vi.fn().mockResolvedValue();
		Object.defineProperty(navigator, "clipboard", {
			value: { writeText },
			configurable: true,
		});
		// A secure page, so the Clipboard API is used (plain http uses a textarea: copyToClipboard.spec).
		Object.defineProperty(window, "isSecureContext", { value: true, configurable: true });
		const w = mountRow(false);
		await w.find("[data-label='Link Telegram']").trigger("click");
		await flushPromises();
		expect(w.find("[data-link-code]").text()).toContain("/link ABC123");
		expect(w.find("[data-link-code]").text()).toContain("@jarvis_bot");
		await w.find("[data-label='Copy']").trigger("click");
		expect(writeText).toHaveBeenCalledWith("/link ABC123");
		w.unmount();
	});
});
