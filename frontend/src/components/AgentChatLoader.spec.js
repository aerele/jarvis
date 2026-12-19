import { nextTick } from "vue";
import { mount } from "@vue/test-utils";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import AgentChatLoader from "@/components/AgentChatLoader.vue";

const agent = {
	agentName: "Ledger",
	avatar: { shape: "circle", color: "#0d9488" },
	job: "Logs receipts.",
	parts: [
		{ kind: "stack", label: "Base stack" },
		{ kind: "memory", label: "Memory" },
	],
};

afterEach(() => vi.unstubAllGlobals());

describe("AgentChatLoader reduced motion", () => {
	it("skips the fill and the chips, shows the awake face, and says ready only when done", async () => {
		vi.stubGlobal("matchMedia", () => ({
			matches: true,
			addEventListener() {},
			removeEventListener() {},
		}));
		const w = mount(AgentChatLoader, { props: { agent } });
		await nextTick();
		expect(w.find(".acl").classes()).toContain("is-awake");
		expect(w.findAll(".acl-chip")).toHaveLength(0);
		expect(w.findAll(".acl-band.is-on")).toHaveLength(2);
		expect(w.text()).toContain("Waking up Ledger");
		await w.setProps({ done: true });
		await nextTick();
		expect(w.text()).toContain("Ledger is ready");
		expect(w.text()).toContain("Logs receipts.");
	});

	it("starts empty with the waking-up words when motion is allowed", () => {
		vi.stubGlobal("matchMedia", () => ({
			matches: false,
			addEventListener() {},
			removeEventListener() {},
		}));
		const w = mount(AgentChatLoader, { props: { agent } });
		expect(w.find(".acl").classes()).not.toContain("is-complete");
		expect(w.findAll(".acl-band.is-on")).toHaveLength(0);
		expect(w.text()).toContain("Waking up Ledger");
		expect(w.text()).toContain("Loading its stacks and memory");
		w.unmount();
	});
});

describe("AgentChatLoader timing", () => {
	beforeEach(() => vi.useFakeTimers());
	afterEach(() => vi.useRealTimers());

	it("lands every chip on its own timer: the glass is full before ready", async () => {
		vi.stubGlobal("matchMedia", () => ({
			matches: false,
			addEventListener() {},
			removeEventListener() {},
		}));
		const w = mount(AgentChatLoader, { props: { agent } });
		await vi.advanceTimersByTimeAsync(6000);
		expect(w.findAll(".acl-band.is-on")).toHaveLength(2);
		expect(w.find(".acl").classes()).not.toContain("is-complete");
		await w.setProps({ done: true });
		await vi.advanceTimersByTimeAsync(600);
		expect(w.find(".acl").classes()).toContain("is-complete");
		w.unmount();
	});
});
