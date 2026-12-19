import { describe, it, expect, vi } from "vitest";
import { mount } from "@vue/test-utils";
import stripSource from "./AgentStrip.vue?raw";

vi.mock("frappe-ui", async () => (await import("./frappeUiStubs.js")).stubs);

import AgentStrip from "./AgentStrip.vue";

const agent = (name) => ({
	name,
	agent_name: `Agent ${name}`,
	avatar: { shape: "circle", color: "#2563eb" },
});

describe("AgentStrip", () => {
	it("shows every agent as a face only, no name on screen (the chat header has none)", () => {
		const w = mount(AgentStrip, {
			props: { agents: [agent("a"), agent("b"), agent("c")], selected: "b" },
		});
		expect(w.findAll("[data-agent]")).toHaveLength(3);
		expect(w.findAll(".agent-avatar")).toHaveLength(3);
		expect(w.find("[data-agent-label]").exists()).toBe(false);
		expect(w.find(".tooltip[data-text='Agent b'] [data-agent='b']").exists()).toBe(true);
		// a face carries its name for screen readers and in a Tooltip
		expect(w.find("[data-agent='a']").attributes("aria-label")).toBe("Agent a");
		expect(w.find(".tooltip[data-text='Agent a'] [data-agent='a']").exists()).toBe(true);
	});

	it("rings the selected face along its own outline, in its own colour", () => {
		const w = mount(AgentStrip, {
			props: { agents: [agent("a"), agent("b")], selected: "a" },
		});
		const ringed = w.find("[data-agent='a'] .agent-avatar").element.parentElement;
		const style = ringed.getAttribute("style") || "";
		// a drop-shadow outline follows the face's shape; a box-shadow circle would cut into it
		expect(style).toContain("drop-shadow");
		expect(style).toContain("#2563eb");
		expect(style).not.toContain("box-shadow");
		const plain = w.find("[data-agent='b'] .agent-avatar").element.parentElement;
		expect(plain.getAttribute("style") || "").not.toContain("drop-shadow");
	});

	it("the open face is 28px, the others 22px", () => {
		const w = mount(AgentStrip, {
			props: { agents: [agent("a"), agent("b")], selected: "a" },
		});
		expect(w.find("[data-agent='a'] .agent-avatar").classes()).toContain("size-7");
		expect(w.find("[data-agent='b'] .agent-avatar").classes()).toContain("size-[22px]");
	});

	it("a turned-off agent sleeps and says so in its Tooltip", () => {
		const offAgent = { ...agent("o"), enabled: 0 };
		const w = mount(AgentStrip, { props: { agents: [agent("a"), offAgent], selected: "a" } });
		expect(w.find("[data-agent='o'] .agent-avatar").classes()).toContain(
			"agent-avatar-sleeping"
		);
		expect(w.find(".tooltip[data-text='Agent o (off)'] [data-agent='o']").exists()).toBe(true);
		expect(w.find("[data-agent='a'] .agent-avatar").classes()).not.toContain(
			"agent-avatar-sleeping"
		);
	});

	it("marks the selected agent and selects on click", async () => {
		const w = mount(AgentStrip, {
			props: { agents: [agent("a"), agent("b")], selected: "a" },
		});
		expect(w.find("[data-agent='a']").attributes("aria-pressed")).toBe("true");
		expect(w.find("[data-agent='b']").attributes("aria-pressed")).toBe("false");
		await w.find("[data-agent='b']").trigger("click");
		expect(w.emitted("select")[0]).toEqual(["b"]);
	});

	it("ends with New agent alone (no Templates beside it), which asks to create", async () => {
		const w = mount(AgentStrip, { props: { agents: [agent("a")] } });
		const buttons = w.findAll("button");
		expect(buttons.at(-1).attributes("data-label")).toBe("New agent");
		expect(w.find("[data-label='Templates']").exists()).toBe(false);
		await buttons.at(-1).trigger("click");
		expect(w.emitted("create")).toHaveLength(1);
	});

	it("a disabled New agent is explained by a Tooltip and does not create", async () => {
		const w = mount(AgentStrip, {
			props: { agents: [], disabled: true, disabledReason: "You have 5 of 5 agents." },
		});
		const btn = w.find("[data-label='New agent']");
		expect(btn.attributes("disabled")).toBeDefined();
		expect(w.find(".tooltip[data-text='You have 5 of 5 agents.']").exists()).toBe(true);
		await btn.trigger("click");
		expect(w.emitted("create")).toBeFalsy();
	});

	it("pins New agent outside the scrolling pills", () => {
		const w = mount(AgentStrip, { props: { agents: [agent("a")] } });
		expect(w.find("[data-agent-scroll] [data-label='New agent']").exists()).toBe(false);
		expect(w.find("[data-label='New agent']").exists()).toBe(true);
	});

	it("is one horizontal strip that scrolls sideways, not a second column", () => {
		const w = mount(AgentStrip, { props: { agents: [agent("a")] } });
		expect(w.find("[data-agent-scroll]").classes()).toContain("overflow-x-auto");
		expect(w.classes()).not.toContain("flex-col");
		expect(stripSource).not.toMatch(/AppSidebar|w-16|border-r/);
	});
});

describe("AgentStrip unread mark", () => {
	it("puts a small dot on the pills named in unread, and only those", () => {
		const w = mount(AgentStrip, {
			props: { agents: [agent("a"), agent("b")], unread: ["b"] },
		});
		expect(w.find("[data-agent='b'] [data-unread]").exists()).toBe(true);
		expect(w.find("[data-agent='a'] [data-unread]").exists()).toBe(false);
		expect(w.find("[data-agent='b'] [data-unread]").attributes("aria-label")).toBe(
			"New reply"
		);
	});

	it("the dot is dark with a ring, so it reads on every agent colour", () => {
		const green = { ...agent("g"), avatar: { shape: "circle", color: "#16a34a" } };
		const w = mount(AgentStrip, {
			props: { agents: [agent("a"), green], selected: "a", unread: ["a", "g"] },
		});
		for (const n of ["a", "g"]) {
			const dot = w.find(`[data-agent='${n}'] [data-unread]`);
			expect(dot.classes()).toContain("bg-surface-gray-7");
			expect(dot.attributes("aria-label")).toBe("New reply");
		}
	});

	it("shows no dot by default", () => {
		const w = mount(AgentStrip, { props: { agents: [agent("a")] } });
		expect(w.find("[data-unread]").exists()).toBe(false);
	});
});

describe("AgentStrip long names", () => {
	it("gives the full name in the face's Tooltip and aria-label, never on screen", () => {
		const long = {
			...agent("a"),
			agent_name: "Overdue invoices follow up for the northern region",
		};
		const w = mount(AgentStrip, { props: { agents: [long, agent("b")], selected: "a" } });
		expect(w.find(`.tooltip[data-text='${long.agent_name}'] [data-agent='a']`).exists()).toBe(
			true
		);
		expect(w.find("[data-agent='a']").attributes("aria-label")).toBe(long.agent_name);
	});

	it("an owner's draft has an orange Draft dot on its face and says so in the Tooltip", () => {
		const draft = { ...agent("d"), draft: true, is_owner: true };
		const w = mount(AgentStrip, { props: { agents: [agent("a"), draft], selected: "d" } });
		const dot = w.find("[data-agent='d'] [data-draft-badge]");
		expect(dot.attributes("aria-label")).toBe("Draft");
		expect(dot.classes()).toContain("bg-orange-500");
		expect(w.find("[data-agent='a'] [data-draft-badge]").exists()).toBe(false);
		const w2 = mount(AgentStrip, { props: { agents: [draft], selected: "x" } });
		expect(w2.find(".tooltip[data-text='Agent d (draft)']").exists()).toBe(true);
		const shared = { ...draft, is_owner: false };
		const w3 = mount(AgentStrip, { props: { agents: [shared], selected: "d" } });
		expect(w3.find("[data-draft-badge]").exists()).toBe(false);
	});

	// Break: a phone header with five faces overflows the row (clipped faces) instead of
	// showing the open one, two more and "+N".
	it("on a phone shows the open agent, two more and +N", async () => {
		const { useShellStore } = await import("@/stores/shell");
		const shell = useShellStore();
		shell.mobile = true;
		const agents = ["a", "b", "c", "d", "e"].map(agent);
		const w = mount(AgentStrip, { props: { agents, selected: "d" } });
		expect(w.findAll("[data-agent]").map((n) => n.attributes("data-agent"))).toEqual([
			"d",
			"a",
			"b",
		]);
		expect(w.find("[data-agent-more]").exists()).toBe(true);
		shell.mobile = false;
	});
});
