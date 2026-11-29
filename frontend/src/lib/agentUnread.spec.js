import { describe, it, expect, vi, beforeEach } from "vitest";
import { nextTick } from "vue";

const shell = vi.hoisted(() => ({ store: null }));
vi.mock("@/stores/shell", async () => {
	const { reactive } = await import("vue");
	shell.store = reactive({
		unreadConvs: new Set(),
		clearUnread(id) {
			const next = new Set(this.unreadConvs);
			next.delete(id);
			this.unreadConvs = next;
		},
	});
	return { useShellStore: () => shell.store };
});
const api = vi.hoisted(() => ({ listAgents: vi.fn() }));
vi.mock("@/api/agentsFramework", () => api);

import {
	anyAgentUnread,
	isAgentUnread,
	loadAgentSignals,
	markAgentSeen,
	publishAgents,
	resetAgentUnread,
	setOpenAgent,
} from "./agentUnread";

const agent = (name, last = null, thread = `T-${name}`) => ({
	name,
	thread,
	last_reply_at: last,
});

beforeEach(() => {
	localStorage.clear();
	resetAgentUnread();
	shell.store.unreadConvs = new Set();
	api.listAgents.mockReset();
});

describe("agentUnread", () => {
	it("treats the first read of an agent as seen: a new browser shows no dots", () => {
		publishAgents([agent("a", "2026-11-02 10:00:00"), agent("b")]);
		expect(isAgentUnread("a")).toBe(false);
		expect(anyAgentUnread.value).toBe(false);
	});

	it("marks an agent whose reply is newer than the seen one, after a later read", () => {
		publishAgents([agent("a", "2026-11-02 10:00:00")]);
		publishAgents([agent("a", "2026-11-02 11:00:00")]);
		expect(isAgentUnread("a")).toBe(true);
		expect(anyAgentUnread.value).toBe(true);
	});

	it("marks an agent that had never replied when its first reply lands", () => {
		publishAgents([agent("a")]);
		publishAgents([agent("a", "2026-11-02 11:00:00")]);
		expect(isAgentUnread("a")).toBe(true);
	});

	it("keeps the seen-at across a reload", () => {
		publishAgents([agent("a", "2026-11-02 10:00:00")]);
		publishAgents([agent("a", "2026-11-02 11:00:00")]);
		markAgentSeen("a");
		resetAgentUnread(); // a reload: storage is read again, nothing else survives
		publishAgents([agent("a", "2026-11-02 11:00:00")]);
		expect(isAgentUnread("a")).toBe(false);
		publishAgents([agent("a", "2026-11-02 12:00:00")]);
		expect(isAgentUnread("a")).toBe(true);
	});

	it("the live signal of the shell store marks the agent whose thread it names", async () => {
		publishAgents([agent("a", "2026-11-02 10:00:00"), agent("b")]);
		shell.store.unreadConvs = new Set(["T-b"]);
		await nextTick();
		expect(isAgentUnread("b")).toBe(true);
		expect(isAgentUnread("a")).toBe(false);
		expect(anyAgentUnread.value).toBe(true);
	});

	it("never marks the agent whose thread is open, and opening one clears its marks", () => {
		publishAgents([agent("a", "2026-11-02 10:00:00")]);
		publishAgents([agent("a", "2026-11-02 11:00:00")]);
		shell.store.unreadConvs = new Set(["T-a"]);
		setOpenAgent("a");
		expect(isAgentUnread("a")).toBe(false);
		expect(shell.store.unreadConvs.has("T-a")).toBe(false);
		setOpenAgent("");
		expect(isAgentUnread("a")).toBe(false); // still seen: the open thread read up to the reply
	});

	it("a reply that arrives while the thread is open counts as seen when the list is read", () => {
		publishAgents([agent("a", "2026-11-02 10:00:00")]);
		setOpenAgent("a");
		publishAgents([agent("a", "2026-11-02 11:00:00")]);
		setOpenAgent("");
		expect(isAgentUnread("a")).toBe(false);
	});

	it("an agent that is gone from the list is not unread", () => {
		publishAgents([agent("a", "2026-11-02 10:00:00")]);
		publishAgents([agent("a", "2026-11-02 11:00:00")]);
		publishAgents([]);
		expect(isAgentUnread("a")).toBe(false);
		expect(anyAgentUnread.value).toBe(false);
	});

	it("survives blocked storage", () => {
		const get = vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
			throw new Error("blocked");
		});
		expect(() => publishAgents([agent("a", "2026-11-02 10:00:00")])).not.toThrow();
		get.mockRestore();
	});

	it("loadAgentSignals reads the list once for the sidebar and never throws", async () => {
		api.listAgents.mockResolvedValue([agent("a", "2026-11-02 10:00:00")]);
		await loadAgentSignals();
		await loadAgentSignals();
		expect(api.listAgents).toHaveBeenCalledTimes(1);
		resetAgentUnread();
		api.listAgents.mockRejectedValue(new Error("no"));
		await expect(loadAgentSignals()).resolves.toBeUndefined();
	});
});
