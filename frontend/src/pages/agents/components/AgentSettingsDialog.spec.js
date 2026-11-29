import { describe, it, expect, vi, beforeEach } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";

const api = vi.hoisted(() => ({ updateAgent: vi.fn(), listModels: vi.fn() }));
vi.mock("@/api/agentsFramework", () => api);
vi.mock("frappe-ui", async () => (await import("./frappeUiStubs.js")).stubs);
vi.mock("./AgentMemorySection.vue", () => ({
	default: { name: "AgentMemorySection", template: "<div class='memory' />" },
}));

import AgentSettingsDialog from "./AgentSettingsDialog.vue";

const agent = (extra = {}) => ({
	name: "UA-1",
	agent_name: "Sales bot",
	instructions: "Answer sales questions.",
	enabled: 1,
	can_edit: true,
	is_owner: true,
	avatar: { shape: "circle", color: "#2563eb" },
	model_ref: "",
	ability: "read",
	ability_label: "Read only",
	can_change: false,
	abilities: ["Reads your ERP data"],
	...extra,
});
const models = [
	{ ref: "a/one", label: "One" },
	{ ref: "a/two", label: "Two" },
];
const mountDialog = async (props = {}) => {
	const w = mount(AgentSettingsDialog, {
		props: { modelValue: true, agent: agent(), ...props },
	});
	await flushPromises();
	return w;
};
const headings = (w) => w.findAll("h3").map((h) => h.text());
const save = (w) => w.find(".dialog-actions [data-label='Save']");

beforeEach(() => {
	api.updateAgent.mockReset();
	api.listModels.mockReset();
	api.listModels.mockResolvedValue(models);
});

describe("AgentSettingsDialog sections", () => {
	it("has the sections in order, with Start over and Delete at the bottom", async () => {
		const w = await mountDialog();
		expect(headings(w)).toEqual([
			"Name",
			"Look",
			"What it does",
			"What it may do",
			"Model",
			"What it remembers about you",
			"Enabled",
		]);
		const actions = w
			.findAll(".dialog-actions [data-label]")
			.map((b) => b.attributes("data-label"));
		expect(actions).toEqual(["Start over", "Delete agent", "Save"]);
	});

	it("shows no tool, tool search or tool picker anywhere", async () => {
		const w = await mountDialog();
		expect(w.text().toLowerCase()).not.toContain("tool");
	});

	it("hides the whole Model row with one or zero models", async () => {
		api.listModels.mockResolvedValue([models[0]]);
		expect(headings(await mountDialog())).not.toContain("Model");
		api.listModels.mockResolvedValue([]);
		expect(headings(await mountDialog())).not.toContain("Model");
		api.listModels.mockRejectedValue(new Error("x"));
		expect(headings(await mountDialog())).not.toContain("Model");
	});

	it("has no Start over without a thread, and no Delete for a shared person", async () => {
		const w = await mountDialog({
			thread: false,
			agent: agent({ is_owner: false, can_edit: false }),
		});
		const actions = w
			.findAll(".dialog-actions [data-label]")
			.map((b) => b.attributes("data-label"));
		expect(actions).toEqual([]);
	});

	it("asks the panel to start over or delete", async () => {
		const w = await mountDialog();
		await w.find("[data-label='Start over']").trigger("click");
		await w.find("[data-label='Delete agent']").trigger("click");
		expect(w.emitted("restart")).toHaveLength(1);
		expect(w.emitted("delete")).toHaveLength(1);
	});
});

describe("AgentSettingsDialog saving", () => {
	it("keeps Save off until something changes", async () => {
		const w = await mountDialog();
		expect(save(w).attributes("disabled")).toBeDefined();
	});

	it("applies every changed field with ONE update_agent call", async () => {
		api.updateAgent.mockResolvedValue(agent({ agent_name: "Bot 2" }));
		const w = await mountDialog();
		await w.findAll("input.fc")[0].setValue("Bot 2");
		await w.find("textarea.fc").setValue("New brief.");
		await w.find("[data-ability='change']").trigger("click");
		await w.find("input.toggle").setValue(false);
		await w.find("[data-color='#16a34a']").trigger("click");
		await w.find("select.select").setValue("a/two");
		await save(w).trigger("click");
		await flushPromises();
		expect(api.updateAgent).toHaveBeenCalledTimes(1);
		expect(api.updateAgent).toHaveBeenCalledWith("UA-1", {
			agent_name: "Bot 2",
			instructions: "New brief.",
			avatar_color: "#16a34a",
			model_ref: "a/two",
			ability: "change",
			enabled: 0,
		});
		expect(w.emitted("updated")).toBeTruthy();
	});

	it("sends only the fields that changed", async () => {
		api.updateAgent.mockResolvedValue(agent());
		const w = await mountDialog();
		await w.find("textarea.fc").setValue("Only the brief.");
		await save(w).trigger("click");
		await flushPromises();
		expect(api.updateAgent).toHaveBeenCalledWith("UA-1", { instructions: "Only the brief." });
	});

	it("a flip of Enabled by the server keeps unsaved text in the brief", async () => {
		const w = await mountDialog();
		await w.find("textarea.fc").setValue("Half typed brief");
		await w.setProps({ agent: agent({ enabled: 0 }) });
		expect(w.find("textarea.fc").element.value).toBe("Half typed brief");
		expect(w.find("input.toggle").element.checked).toBe(false);
		expect(save(w).attributes("disabled")).toBeUndefined();
	});

	it("a fresh brief from the server replaces a clean draft but not a dirty one", async () => {
		const w = await mountDialog();
		await w.setProps({ agent: agent({ instructions: "Server v2" }) });
		expect(w.find("textarea.fc").element.value).toBe("Server v2");
		await w.find("textarea.fc").setValue("My edit");
		await w.setProps({ agent: agent({ instructions: "Server v3" }) });
		expect(w.find("textarea.fc").element.value).toBe("My edit");
	});

	it("refuses an empty name", async () => {
		const w = await mountDialog();
		await w.findAll("input.fc")[0].setValue("  ");
		await save(w).trigger("click");
		expect(api.updateAgent).not.toHaveBeenCalled();
		expect(w.find(".err").text()).toBe("Give your agent a name.");
	});

	it("shows the server's reason and stays open", async () => {
		api.updateAgent.mockRejectedValue(new Error("Not allowed."));
		const w = await mountDialog();
		await w.find("textarea.fc").setValue("x");
		await save(w).trigger("click");
		await flushPromises();
		expect(w.find(".err").text()).toContain("Not allowed.");
		expect(w.emitted("update:modelValue")).toBeUndefined();
	});
});

describe("AgentSettingsDialog, what it may do", () => {
	it("shows the agent's plain lines", async () => {
		const w = await mountDialog();
		expect(w.find("[data-ability-lines]").text()).toContain("Reads your ERP data");
	});

	it("does not show the stored lines under a choice that is not saved yet", async () => {
		const w = await mountDialog();
		const lines = () => w.findAll("[data-ability-lines] li").map((l) => l.text());
		const stored = lines();
		await w.find("[data-ability='change']").trigger("click");
		// the chosen option's own short list, not the stored lines of the saved level
		expect(lines()).not.toEqual(stored);
		expect(lines().at(-1)).toBe("Asks you before it changes or sends anything");
		await w.find("[data-ability='read']").trigger("click");
		expect(lines()).toEqual(stored);
	});

	it("a custom set shows the Badge and is replaced only after a confirm", async () => {
		api.updateAgent.mockResolvedValue(agent());
		const w = await mountDialog({
			agent: agent({ ability: "custom", ability_label: "Custom" }),
		});
		expect(w.find(".badge").text()).toBe("Custom");
		await w.find("[data-ability='read']").trigger("click");
		expect(w.find("[data-ability-confirm]").exists()).toBe(true);
		expect(save(w).attributes("disabled")).toBeDefined();
		await w.find("[data-ability-confirm] [data-label='Cancel']").trigger("click");
		expect(w.find("[data-ability-confirm]").exists()).toBe(false);
		await w.find("[data-ability='change']").trigger("click");
		await w.find("[data-ability-confirm] [data-label='Replace']").trigger("click");
		await save(w).trigger("click");
		await flushPromises();
		expect(api.updateAgent).toHaveBeenCalledWith("UA-1", { ability: "change" });
	});

	it("never sends a custom set back", async () => {
		api.updateAgent.mockResolvedValue(agent());
		const w = await mountDialog({ agent: agent({ ability: "custom" }) });
		await w.find("textarea.fc").setValue("x");
		await save(w).trigger("click");
		await flushPromises();
		expect(api.updateAgent.mock.calls[0][1]).toEqual({ instructions: "x" });
	});
});

describe("AgentSettingsDialog for a shared person", () => {
	const shared = () => agent({ is_owner: false, can_edit: false });

	it("shows the gear's content read only: the brief is readable text, no Save", async () => {
		const w = await mountDialog({ agent: shared() });
		expect(w.find("[data-brief]").text()).toBe("Answer sales questions.");
		expect(w.find("textarea.fc").exists()).toBe(false);
		expect(save(w).exists()).toBe(false);
		// no Enabled switch for a shared person: only the owner switches an agent off
		expect(headings(w)).not.toContain("Enabled");
		expect(w.find("[data-ability='change']").attributes("disabled")).toBeDefined();
		expect(w.findAll("input.fc")[0].attributes("disabled")).toBeDefined();
	});

	it("still has their own memory", async () => {
		const w = await mountDialog({ agent: shared() });
		expect(headings(w)).toContain("What it remembers about you");
		expect(w.find(".memory").exists()).toBe(true);
	});
});
