import { describe, it, expect, vi, beforeEach } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";

const api = vi.hoisted(() => ({
	getMyMemory: vi.fn(),
	setMyMemory: vi.fn(),
	clearMyMemory: vi.fn(),
}));
vi.mock("@/api/agentsFramework", () => api);
vi.mock("frappe-ui", async () => (await import("./frappeUiStubs.js")).stubs);

import AgentMemorySection from "./AgentMemorySection.vue";

const mem = (content, version = "v1") => ({
	agent: "a1",
	content,
	version,
	bytes: content.length,
	max_bytes: 8192,
});

beforeEach(() => {
	Object.values(api).forEach((f) => f.mockReset());
	api.getMyMemory.mockResolvedValue(mem("Likes short answers."));
});

describe("AgentMemorySection", () => {
	it("shows my memory for this agent", async () => {
		const w = mount(AgentMemorySection, { props: { agent: { name: "a1" } } });
		await flushPromises();
		expect(api.getMyMemory).toHaveBeenCalledWith("a1");
		expect(w.find("textarea.fc").element.value).toBe("Likes short answers.");
	});

	it("Clear calls clear_my_memory and empties the box", async () => {
		api.clearMyMemory.mockResolvedValue(mem("", "v2"));
		const w = mount(AgentMemorySection, { props: { agent: { name: "a1" } } });
		await flushPromises();
		await w.find("[data-label='Clear']").trigger("click");
		await flushPromises();
		expect(api.clearMyMemory).toHaveBeenCalledWith("a1");
		expect(w.find("textarea.fc").element.value).toBe("");
	});

	it("Save sends the text with the version it was read at", async () => {
		api.setMyMemory.mockResolvedValue(mem("New.", "v2"));
		const w = mount(AgentMemorySection, { props: { agent: { name: "a1" } } });
		await flushPromises();
		await w.find("textarea.fc").setValue("New.");
		await w.find("[data-label='Save']").trigger("click");
		await flushPromises();
		expect(api.setMyMemory).toHaveBeenCalledWith("a1", "New.", "v1");
	});

	it("keeps Save off until the text changes", async () => {
		const w = mount(AgentMemorySection, { props: { agent: { name: "a1" } } });
		await flushPromises();
		expect(w.find("[data-label='Save']").attributes("disabled")).toBeDefined();
	});

	it("says what it is and hides the byte counter while there is room", async () => {
		const w = mount(AgentMemorySection, { props: { agent: { name: "a1" } } });
		await flushPromises();
		expect(w.text()).toContain("What it remembers about you. Only you see this.");
		expect(w.text()).not.toContain("bytes");
		expect(w.find("[data-memory-full]").exists()).toBe(false);
	});

	it("shows Almost full. only from 90% of the limit", async () => {
		api.getMyMemory.mockResolvedValue({ ...mem("x"), bytes: 7373, max_bytes: 8192 });
		const w = mount(AgentMemorySection, { props: { agent: { name: "a1" } } });
		await flushPromises();
		expect(w.find("[data-memory-full]").text()).toBe("Almost full.");
		api.getMyMemory.mockResolvedValue({ ...mem("x"), bytes: 7372, max_bytes: 8192 });
		const w2 = mount(AgentMemorySection, { props: { agent: { name: "a1" } } });
		await flushPromises();
		expect(w2.find("[data-memory-full]").exists()).toBe(false);
	});
});
