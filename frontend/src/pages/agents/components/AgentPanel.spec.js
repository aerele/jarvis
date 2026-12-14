import { describe, it, expect, vi, beforeEach } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";

const fw = vi.hoisted(() => ({ deleteAgent: vi.fn() }));
const ua = vi.hoisted(() => ({ resetUserAgentChat: vi.fn() }));
vi.mock("@/api/agentsFramework", () => fw);
vi.mock("@/api/userAgents", () => ua);
// TabButtons: one radio-like button per option; the model is the option's value.
vi.mock("frappe-ui", async () => ({
	...(await import("./frappeUiStubs.js")).stubs,
	TabButtons: {
		props: ["buttons", "modelValue"],
		emits: ["update:modelValue"],
		template: `<div class="tab-buttons"><button v-for="b in buttons" :key="b.value" class="tab" :data-tab="b.value" :aria-selected="modelValue === b.value" @click="$emit('update:modelValue', b.value)">{{ b.label }}</button></div>`,
	},
}));
const runsSection = vi.hoisted(() => ({ hasRuns: true }));
vi.mock("./AgentRunsView.vue", () => ({
	default: { emits: ["back"], template: "<div data-runs-view />" },
}));
vi.mock("./AgentRunsSection.vue", () => ({
	default: {
		template:
			"<div data-section='runs'><slot :has-runs='runsSection.hasRuns' /></div>",
		setup: () => ({ runsSection }),
	},
}));
vi.mock("./AgentLibrarySection.vue", () => ({
	default: {
		props: ["agent", "active"],
		emits: ["count"],
		template:
			"<div data-section='library' :data-active='String(active)'><button class='lib-count' @click=\"$emit('count', 11)\" /></div>",
	},
}));
vi.mock("./AgentRoutinesSection.vue", () => ({
	default: {
		props: ["agent", "thread", "hasRuns"],
		emits: ["ask", "view-runs"],
		template:
			"<div data-section='routines' :data-thread='thread' :data-has-runs='String(hasRuns)'><button class='ask' @click=\"$emit('ask', 'Help me add a routine to this agent.')\" /><button class='view-runs' @click=\"$emit('view-runs')\" /></div>",
	},
}));
vi.mock("./AgentAppsSection.vue", () => ({
	default: {
		emits: ["choose"],
		template:
			"<div data-section='apps'><button class='choose' @click=\"$emit('choose')\" /></div>",
	},
}));
vi.mock("./AgentTelegramSection.vue", () => ({
	default: { template: "<div data-section='telegram' />" },
}));
vi.mock("./AgentSettingsDialog.vue", () => ({
	default: {
		props: ["modelValue", "agent", "thread", "section"],
		emits: ["restart", "delete", "updated", "update:modelValue"],
		template:
			"<div v-if='modelValue' class='settings' :data-thread='thread' :data-open-at='section'><button class='r' @click=\"$emit('restart')\" /><button class='d' @click=\"$emit('delete')\" /></div>",
	},
}));
vi.mock("./AgentChangesList.vue", () => ({
	default: { props: ["agent"], template: "<div class='changes' :data-agent='agent' />" },
}));
vi.mock("./AgentAccessDialog.vue", () => ({ default: { template: "<div class='access' />" } }));

import { toast } from "frappe-ui";
import AgentPanel from "./AgentPanel.vue";

const agent = (extra = {}) => ({
	name: "UA-1",
	agent_name: "Sales bot",
	enabled: true,
	is_owner: true,
	can_edit: true,
	avatar: { shape: "circle", color: "#2563eb" },
	...extra,
});
const mountPanel = (props = {}) => mount(AgentPanel, { props: { agent: agent(), ...props } });
const sections = (w) => w.findAll("[data-section]").map((s) => s.attributes("data-section"));

beforeEach(() => {
	fw.deleteAgent.mockReset();
	ua.resetUserAgentChat.mockReset();
});

describe("AgentPanel as one column with an Activity | Library switch", () => {
	it("the Changes tab mounts the changes list for this agent only when opened", async () => {
		const w = mountPanel();
		expect(w.find(".changes").exists()).toBe(false);
		await w.findAll(".tab")[2].trigger("click");
		expect(w.find(".changes").attributes("data-agent")).toBe("UA-1");
	});

	it("is one scrollable column with the two-view switch and no brief", () => {
		const w = mountPanel();
		expect(w.find("[data-activity]").classes()).toContain("overflow-y-auto");
		expect(w.find("[data-panel-tabs]").exists()).toBe(true);
		expect(w.findAll(".tab").map((t) => t.text())).toEqual(["Activity", "Library", "Changes"]);
		expect(w.text()).not.toMatch(/Brief|Integrations|Memories/);
		expect(w.find("h2.sr-only").text()).toBe("Activity");
	});

	it("shows runs, routines, computer, one Connections card with Apps and Telegram to the owner", () => {
		expect(sections(mountPanel())).toEqual([
			"runs",
			"routines",
			"computer",
			"connections",
			"apps",
			"telegram",
			"library",
		]);
		const conn = mountPanel().find("[data-section='connections']");
		expect(conn.find("h3").text()).toBe("Connections");
		expect(conn.findAll("[data-section]").map((n) => n.attributes("data-section"))).toEqual([
			"apps",
			"telegram",
		]);
	});

	it("keeps runs for a shared person but no Telegram row", () => {
		const w = mountPanel({ agent: agent({ is_owner: false, can_edit: false }) });
		expect(sections(w)).toEqual([
			"runs",
			"routines",
			"computer",
			"connections",
			"apps",
			"library",
		]);
	});

	it("has no Recent runs list and no Waiting for you label", () => {
		const w = mountPanel();
		expect(w.find("[data-section='recent']").exists()).toBe(false);
		expect(w.text()).not.toMatch(/Recent runs|Waiting for you/);
	});

	it("switches views with v-show: both stay mounted and nothing remounts", async () => {
		const w = mountPanel();
		// v-show only sets display: none, so the views stay in the DOM
		const hidden = (view) =>
			/display: none/.test(w.find(`[data-view='${view}']`).attributes("style") || "");
		const lib = w.find("[data-section='library']").element;
		const routines = w.find("[data-section='routines']").element;
		expect([hidden("activity"), hidden("library")]).toEqual([false, true]);
		expect(w.find("[data-section='library']").attributes("data-active")).toBe("false");
		await w.find("[data-tab='library']").trigger("click");
		await flushPromises();
		expect([hidden("activity"), hidden("library")]).toEqual([true, false]);
		expect(w.find("[data-section='library']").attributes("data-active")).toBe("true");
		await w.find("[data-tab='activity']").trigger("click");
		await flushPromises();
		expect([hidden("activity"), hidden("library")]).toEqual([false, true]);
		expect(w.find("[data-section='library']").element).toBe(lib);
		expect(w.find("[data-section='routines']").element).toBe(routines);
	});

	it("shows the Library item count in its label once there are items", async () => {
		const w = mountPanel();
		expect(w.find("[data-tab='library']").text()).toBe("Library");
		await w.find(".lib-count").trigger("click");
		expect(w.find("[data-tab='library']").text()).toBe("Library 11");
	});

	it("View runs swaps the panel body for the Runs view and Back returns to the panel", async () => {
		const w = mountPanel();
		expect(w.find("[data-section='routines']").attributes("data-has-runs")).toBe("true");
		expect(w.find("[data-runs-view]").exists()).toBe(false);
		await w.find(".view-runs").trigger("click");
		expect(w.find("[data-runs-view]").exists()).toBe(true);
		expect(w.find("[data-panel-head]").element.style.display).toBe("none");
		expect(w.find("[data-activity]").element.style.display).toBe("none");
		w.findComponent("[data-runs-view]").vm.$emit("back");
		await flushPromises();
		expect(w.find("[data-runs-view]").exists()).toBe(false);
		expect(w.find("[data-panel-head]").element.style.display).not.toBe("none");
		expect(w.find("[data-activity]").element.style.display).not.toBe("none");
	});

	it("passes a sentence from New routine up to the frame", async () => {
		const w = mountPanel();
		await w.find(".ask").trigger("click");
		expect(w.emitted("ask")[0]).toEqual(["Help me add a routine to this agent."]);
	});
});

describe("AgentPanel head", () => {
	it("centres a large avatar with the name under it, at the top of the panel", () => {
		const w = mountPanel();
		const head = w.find("[data-panel-head]");
		expect(head.classes()).toContain("flex-col");
		expect(head.classes()).toContain("items-center");
		expect(head.find(".agent-avatar").classes()).toContain("size-[72px]");
		expect(head.text()).toContain("Sales bot");
		expect(head.html().indexOf("agent-avatar")).toBeLessThan(head.html().indexOf("Sales bot"));
	});

	it("keeps the gear as an icon button with a tooltip, and no hide control (the chat header has the one)", async () => {
		const w = mountPanel();
		expect(
			w.find(".tooltip[data-text='Agent settings'] [data-icon='settings']").exists()
		).toBe(true);
		expect(w.find("[data-label='Hide panel']").exists()).toBe(false);
		expect(w.find("[data-icon='chevrons-right']").exists()).toBe(false);
	});

	it("keeps Share visible to the owner under the name", () => {
		const w = mountPanel();
		const html = w.find("[data-panel-head]").html();
		expect(html.indexOf("Sales bot")).toBeLessThan(html.indexOf('data-label="Share"'));
	});
});

describe("AgentPanel header", () => {
	it("has no Chat button: the chat is the page", () => {
		expect(mountPanel().find("[data-label='Chat']").exists()).toBe(false);
	});

	it("shows Share to the owner and the badge to a shared user", () => {
		expect(mountPanel().find("[data-label='Share']").exists()).toBe(true);
		const w = mountPanel({ agent: agent({ is_owner: false }) });
		expect(w.find("[data-label='Share']").exists()).toBe(false);
		expect(w.text()).toContain("Shared with you");
	});

	it("puts the Shared with you badge under the name, where Share sits for the owner", () => {
		const w = mountPanel({ agent: agent({ is_owner: false }) });
		const head = w.find("[data-panel-head]");
		const html = head.html();
		expect(html.indexOf("Sales bot")).toBeLessThan(html.indexOf("Shared with you"));
		expect(head.find("[data-agent-name]").text()).not.toContain("Shared with you");
	});

	it("gives everyone the gear, a shared person too, and opens the settings", async () => {
		for (const a of [agent(), agent({ is_owner: false, can_edit: false })]) {
			const w = mountPanel({ agent: a });
			const gear = w.find("[data-label='Agent settings']");
			expect(gear.exists()).toBe(true);
			expect(w.find(".settings").exists()).toBe(false);
			await gear.trigger("click");
			expect(w.find(".settings").exists()).toBe(true);
		}
	});

	it("keeps the gear without a thread (/agents), where Enabled lives", async () => {
		const w = mountPanel({ thread: false });
		await w.find("[data-label='Agent settings']").trigger("click");
		expect(w.find(".settings").attributes("data-thread")).toBe("false");
		expect(w.find("[data-section='routines']").attributes("data-thread")).toBe("false");
	});
});

describe("Start over", () => {
	const ask = async (w) => {
		await w.find("[data-label='Agent settings']").trigger("click");
		await w.find(".settings .r").trigger("click");
	};

	it("closes the settings, asks, then resets and tells the frame the new thread", async () => {
		const res = { conversation: "C2", agent: "UA-1" };
		ua.resetUserAgentChat.mockResolvedValue(res);
		const w = mountPanel();
		await ask(w);
		expect(w.find(".settings").exists()).toBe(false);
		expect(ua.resetUserAgentChat).not.toHaveBeenCalled();
		expect(w.find(".dialog").text()).toContain(
			"This starts a fresh chat with Sales bot. The old chat is archived."
		);
		await w.find(".dialog [data-confirm]").trigger("click");
		await flushPromises();
		expect(ua.resetUserAgentChat).toHaveBeenCalledWith("UA-1");
		expect(w.emitted("restarted")[0]).toEqual([res]);
		expect(w.find(".dialog").exists()).toBe(false);
	});

	it("Cancel resets nothing", async () => {
		const w = mountPanel();
		await ask(w);
		await w.find(".dialog [data-label='Cancel']").trigger("click");
		expect(ua.resetUserAgentChat).not.toHaveBeenCalled();
		expect(w.find(".dialog").exists()).toBe(false);
	});

	it("shows the server's refusal and stays", async () => {
		const err = vi.spyOn(toast, "error");
		ua.resetUserAgentChat.mockRejectedValue(new Error("This agent is off."));
		const w = mountPanel();
		await ask(w);
		await w.find(".dialog [data-confirm]").trigger("click");
		await flushPromises();
		expect(err).toHaveBeenCalled();
		expect(w.emitted("restarted")).toBeFalsy();
	});
});

describe("Delete agent", () => {
	const ask = async (w) => {
		await w.find("[data-label='Agent settings']").trigger("click");
		await w.find(".settings .d").trigger("click");
	};

	it("the owner deletes after a confirmation", async () => {
		fw.deleteAgent.mockResolvedValue({ name: "UA-1" });
		const w = mountPanel();
		await ask(w);
		expect(fw.deleteAgent).not.toHaveBeenCalled();
		expect(w.find(".dialog").text()).toContain("Delete Sales bot?");
		await w.find(".dialog [data-confirm]").trigger("click");
		await flushPromises();
		expect(fw.deleteAgent).toHaveBeenCalledWith("UA-1");
		expect(w.emitted("deleted")[0]).toEqual(["UA-1"]);
	});

	it("shows the server's refusal and keeps the agent", async () => {
		const err = vi.spyOn(toast, "error");
		fw.deleteAgent.mockRejectedValue(new Error("Other people have routines on this agent."));
		const w = mountPanel();
		await ask(w);
		await w.find(".dialog [data-confirm]").trigger("click");
		await flushPromises();
		expect(err).toHaveBeenCalled();
		expect(w.emitted("deleted")).toBeFalsy();
	});
});

describe("AgentPanel Choose apps", () => {
	it("opens the settings at the Abilities tab", async () => {
		const w = mountPanel();
		expect(w.find(".settings").exists()).toBe(false);
		await w.find("[data-section='apps'] .choose").trigger("click");
		expect(w.find(".settings").attributes("data-open-at")).toBe("abilities");
	});
});
