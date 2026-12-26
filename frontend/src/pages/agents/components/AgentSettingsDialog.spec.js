import { describe, it, expect, vi, beforeEach } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";

const api = vi.hoisted(() => ({
	updateAgent: vi.fn(),
	listModels: vi.fn(),
	listSiteLogins: vi.fn(),
	getAgent: vi.fn(),
	deleteSiteLogin: vi.fn(),
	saveSiteLogin: vi.fn(),
	removeChannelGroup: vi.fn(),
	listMyApps: vi.fn(),
	listAgents: vi.fn(),
}));
vi.mock("@/api/agentsFramework", () => api);
const shell = vi.hoisted(() => ({ openSettings: vi.fn() }));
vi.mock("@/stores/shell", () => ({ useShellStore: () => shell }));
// TabButtons: one radio-like button per option (its data-tab hook rides on the button, and the
// iconRight component, the red dot of a refused tab, renders inside it).
vi.mock("frappe-ui", async () => ({
	...(await import("./frappeUiStubs.js")).stubs,
	TabButtons: {
		props: ["buttons", "modelValue"],
		emits: ["update:modelValue"],
		template: `<div class="tab-buttons"><button v-for="b in buttons" :key="b.value" role="tab" :data-tab="b['data-tab']" :aria-selected="modelValue === b.value ? 'true' : 'false'" @click="$emit('update:modelValue', b.value)">{{ b.label }}<component :is="b.iconRight" v-if="b.iconRight" /></button></div>`,
	},
}));
const syncLoop = vi.hoisted(() => ({ waitForAgentSync: vi.fn() }));
vi.mock("@/lib/agentSync", () => syncLoop);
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
	avatar: { shape: "circle", color: "#7c3aed" },
	model_ref: "",
	ability: "change",
	ability_label: "Standard",
	can_change: false,
	abilities: ["Reads records and runs reports"],
	routines_enabled: true,
	apps: [{ key: "gmail", label: "Gmail" }],
	...extra,
});
const MY_APPS = {
	apps: [
		{ connector: "C-1", key: "gmail", label: "Gmail", connected: true },
		{ connector: "C-2", key: "slack", label: "Slack", connected: true },
	],
	catalogue_route: "/?settings=connectors",
};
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
const tabNames = (w) => w.findAll("[role='tab']").map((t) => t.text());
const goTo = async (w, key) => {
	await w.find(`[data-tab='${key}']`).trigger("click");
	return w;
};
const mountAt = async (key, props) => goTo(await mountDialog(props), key);
const more = async (w) => {
	await w.find("[data-more-options]").trigger("click");
	return w;
};
const activeTab = (w) => w.find("[role='tab'][aria-selected='true']").attributes("data-tab");
const save = (w) => w.find("[data-settings-footer] [data-label='Save']");

beforeEach(() => {
	api.updateAgent.mockReset();
	api.listModels.mockReset();
	api.listSiteLogins.mockReset();
	api.listSiteLogins.mockResolvedValue([]);
	api.listModels.mockResolvedValue(models);
	api.getAgent.mockReset();
	api.listMyApps.mockReset();
	api.listMyApps.mockResolvedValue(MY_APPS);
	api.listAgents.mockReset();
	api.listAgents.mockResolvedValue([
		{ name: "UA-1", agent_name: "Sales bot", enabled: true },
		{ name: "UA-2", agent_name: "Manufacturing", enabled: true, is_owner: true },
		{ name: "UA-4", agent_name: "Ravi bot", enabled: true, is_owner: false },
		{ name: "UA-3", agent_name: "Old draft", enabled: true, is_owner: true, draft: true },
	]);
	shell.openSettings.mockReset();
	syncLoop.waitForAgentSync.mockReset();
	syncLoop.waitForAgentSync.mockResolvedValue("ready");
});

describe("AgentSettingsDialog: made from a template", () => {
	it("shows a read-only Made from line with the template name and version", async () => {
		const w = await mountDialog({
			agent: agent({ made_from: { name: "Collections watch", version: 3 } }),
		});
		const line = w.find("[data-made-from]");
		expect(line.text()).toBe("Collections watch (version 3)");
		expect(line.element.tagName).toBe("P");
		// read only: no field of its own, and a save of the dialog does not carry it
		expect(w.find("input[value='Collections watch']").exists()).toBe(false);
	});

	it("says so in plain words when the template is gone or no longer shared", async () => {
		const w = await mountDialog({ agent: agent({ made_from: { name: "", version: 2 } }) });
		expect(w.find("[data-made-from]").text()).toBe(
			"A template you can no longer open (version 2)"
		);
	});

	it("shows no line for an agent that was not made from a template", async () => {
		for (const made_from of [null, undefined]) {
			const w = await mountDialog({ agent: agent({ made_from }) });
			expect(w.find("[data-made-from]").exists()).toBe(false);
		}
	});

	it("is on the About tab only, and the same for a person it is shared with", async () => {
		const w = await mountDialog({
			agent: agent({
				is_owner: false,
				can_edit: false,
				made_from: { name: "T", version: 0 },
			}),
		});
		expect(w.find("[data-made-from]").text()).toBe("T");
		await goTo(w, "abilities");
		expect(w.find("[data-made-from]").exists()).toBe(false);
	});
});

describe("AgentSettingsDialog tabs", () => {
	it("has the tabs in order for the owner, with Start over and Delete at the bottom", async () => {
		const w = await mountDialog({ agent: agent({ computer_available: true }) });
		expect(tabNames(w)).toEqual([
			"About",
			"Abilities",
			"Computer",
			"Logins",
			"Telegram",
			"Memory",
		]);
		expect(activeTab(w)).toBe("about");
		const actions = w
			.findAll("[data-settings-footer] [data-label]")
			.map((b) => b.attributes("data-label"));
		// the footer is only the draft's buttons; Start over and Delete live on About
		expect(actions).toEqual(["Save"]);
		const other = w.find("[data-section='other-actions']");
		expect(other.text()).toContain("Other actions");
		expect(other.text()).toContain("A fresh chat. The old chat is archived.");
		expect(other.text()).toContain("Deletes its routines and their run history.");
	});

	it("shows the agent's face and name as the title, and Settings under it", async () => {
		const w = await mountDialog();
		expect(w.find("[data-settings-title]").text()).toBe("Sales bot");
		expect(w.find("[data-settings-sub]").text()).toBe("Settings");
		const shared = await mountDialog({ agent: agent({ is_owner: false, can_edit: false }) });
		expect(shared.find("[data-settings-sub]").text()).toBe(
			"Shared with you. Only the owner can change it."
		);
	});

	it("opens the Abilities tab when a card asks for the abilities section", async () => {
		const w = await mountDialog({ modelValue: false, section: "abilities" });
		await w.setProps({ modelValue: true });
		await flushPromises();
		expect(activeTab(w)).toBe("abilities");
		expect(w.find("[data-tab-panel='abilities']").exists()).toBe(true);
	});

	it("keeps the tabs and the Save bar in one fixed shell and starts each tab at its top", async () => {
		const w = await mountDialog();
		const shell = w.find("[data-shell]");
		expect(shell.find("[data-settings-tabs]").exists()).toBe(true);
		expect(shell.find("[data-settings-footer]").exists()).toBe(true);
		// the panels are the only scroll box, and the bar is outside it
		const body = shell.find("[data-body]");
		expect(body.find("[data-tab-panel='about']").exists()).toBe(true);
		expect(body.find("[data-settings-footer]").exists()).toBe(false);
		body.element.scrollTop = 120;
		await goTo(w, "memory");
		expect(body.element.scrollTop).toBe(0);
	});

	it("shows the Save footer only on About, Abilities, Computer and Telegram", async () => {
		const w = await mountDialog({ agent: agent({ computer_available: true }) });
		for (const key of ["about", "abilities", "computer", "telegram"]) {
			await goTo(w, key);
			expect(w.find("[data-settings-footer]").exists()).toBe(true);
		}
		for (const key of ["logins", "memory"]) {
			await goTo(w, key);
			expect(w.find("[data-settings-footer]").exists()).toBe(false);
		}
	});

	it("has Start over and Delete on About only", async () => {
		const w = await mountDialog();
		expect(w.find("[data-label='Start over']").exists()).toBe(true);
		expect(w.find("[data-label='Delete']").exists()).toBe(true);
		await goTo(w, "abilities");
		expect(w.find("[data-label='Start over']").exists()).toBe(false);
		expect(w.find("[data-label='Delete']").exists()).toBe(false);
	});

	it("shows Unsaved changes with Discard once the draft differs, and Discard resets it", async () => {
		const w = await mountDialog();
		expect(w.find("[data-unsaved]").exists()).toBe(false);
		expect(w.find("[data-discard]").exists()).toBe(false);
		await w.findAll("input.fc")[0].setValue("Bot 2");
		expect(w.find("[data-unsaved]").text()).toBe("Unsaved changes");
		expect(save(w).attributes("disabled")).toBeUndefined();
		await w.find("[data-discard]").trigger("click");
		expect(w.findAll("input.fc")[0].element.value).toBe("Sales bot");
		expect(w.find("[data-unsaved]").exists()).toBe(false);
		expect(save(w).attributes("disabled")).toBeDefined();
		expect(api.updateAgent).not.toHaveBeenCalled();
	});

	it("shows no Computer tab where the site has no computer, and still the Logins tab", async () => {
		const w = await mountDialog();
		expect(tabNames(w)).toEqual(["About", "Abilities", "Logins", "Telegram", "Memory"]);
		await goTo(w, "logins");
		await flushPromises();
		expect(w.find("[data-logins-off]").exists()).toBe(true);
		expect(api.listSiteLogins).not.toHaveBeenCalled();
	});

	it("a shared person has no Telegram or Computer tab, and always a Logins tab", async () => {
		const shared = { is_owner: false, can_edit: false, computer_available: true };
		expect(tabNames(await mountDialog({ agent: agent(shared) }))).toEqual([
			"About",
			"Abilities",
			"Logins",
			"Memory",
		]);
		expect(
			tabNames(await mountDialog({ agent: agent({ ...shared, logins_available: true }) }))
		).toEqual(["About", "Abilities", "Logins", "Memory"]);
	});

	it("About holds the name, the brief and the Switched on switch, never a tool word", async () => {
		const w = await mountDialog();
		expect(w.find("[data-tab-panel='about']").text()).toContain("Switched on");
		expect(w.text().toLowerCase()).not.toContain("tool");
		expect(w.text()).not.toMatch(/[\u2013\u2014]/);
	});

	it("hides the whole Model row with one or zero models", async () => {
		// Effort stays, so find the Model row by one of its options
		const MODEL = "select.fc option[value='a/one']";
		api.listModels.mockResolvedValue([models[0]]);
		expect((await mountDialog()).find(MODEL).exists()).toBe(false);
		api.listModels.mockResolvedValue([]);
		expect((await mountDialog()).find(MODEL).exists()).toBe(false);
		api.listModels.mockRejectedValue(new Error("x"));
		expect((await mountDialog()).find(MODEL).exists()).toBe(false);
		api.listModels.mockResolvedValue(models);
		expect((await mountDialog()).find(MODEL).exists()).toBe(true);
	});

	it("has no Start over without a thread, and no Delete for a shared person", async () => {
		const w = await mountDialog({
			thread: false,
			agent: agent({ is_owner: false, can_edit: false }),
		});
		const actions = w
			.findAll("[data-settings-footer] [data-label]")
			.map((b) => b.attributes("data-label"));
		expect(actions).toEqual([]);
	});

	it("asks the panel to start over or delete", async () => {
		const w = await mountDialog();
		await w.find("[data-label='Start over']").trigger("click");
		await w.find("[data-label='Delete']").trigger("click");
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
		await w.find("[data-section='enabled'] input.toggle").setValue(false);
		await w.find("[data-color='#db2777']").trigger("click");
		await w.find("select.fc").setValue("a/two");
		await save(w).trigger("click");
		await flushPromises();
		expect(api.updateAgent).toHaveBeenCalledTimes(1);
		expect(api.updateAgent).toHaveBeenCalledWith("UA-1", {
			agent_name: "Bot 2",
			instructions: "New brief.",
			avatar_color: "#db2777",
			model_ref: "a/two",
			enabled: 0,
		});
		expect(w.emitted("updated")).toBeTruthy();
	});

	it("a change of Effort is sent as thinking_level", async () => {
		api.updateAgent.mockResolvedValue(agent({ thinking_level: "high" }));
		const w = await mountDialog();
		// Model is the first select, Effort the one under it
		await w.findAll("select.fc")[1].setValue("high");
		await save(w).trigger("click");
		await flushPromises();
		expect(api.updateAgent).toHaveBeenCalledWith("UA-1", { thinking_level: "high" });
	});

	it("sends only the fields that changed", async () => {
		api.updateAgent.mockResolvedValue(agent());
		const w = await mountDialog();
		await w.find("textarea.fc").setValue("Only the brief.");
		await save(w).trigger("click");
		await flushPromises();
		expect(api.updateAgent).toHaveBeenCalledWith("UA-1", { instructions: "Only the brief." });
	});

	it("Company notes is its own textarea and is sent as company_notes", async () => {
		api.updateAgent.mockResolvedValue(agent());
		const w = await mountDialog({ agent: agent({ company_notes: "We sell tiles." }) });
		const box = w.find("textarea[data-label='Company notes']");
		expect(box.element.value).toBe("We sell tiles.");
		await box.setValue("We sell tiles and paint.");
		await save(w).trigger("click");
		await flushPromises();
		expect(api.updateAgent).toHaveBeenCalledWith("UA-1", {
			company_notes: "We sell tiles and paint.",
		});
	});

	it("a flip of Enabled by the server keeps unsaved text in the brief", async () => {
		const w = await mountDialog();
		await w.find("textarea.fc").setValue("Half typed brief");
		await w.setProps({ agent: agent({ enabled: 0 }) });
		expect(w.find("textarea.fc").element.value).toBe("Half typed brief");
		expect(w.find("[data-section='enabled'] input.toggle").element.checked).toBe(false);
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
		expect(activeTab(w)).toBe("about");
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

describe("AgentSettingsDialog, abilities", () => {
	it("says in one sentence what every agent can do, with no level choice", async () => {
		const w = await goTo(await mountDialog(), "abilities");
		expect(w.find("[data-ability-line]").text()).toBe(
			"Reads and changes them. Every change asks you first."
		);
		expect(w.find("[data-ability-lines]").exists()).toBe(false);
		expect(w.text()).not.toContain("Read only");
		expect(w.text()).not.toContain("Can make changes");
	});

	it("a legacy custom agent keeps its own plain lines", async () => {
		const w = await goTo(
			await mountDialog({ agent: agent({ ability: "custom" }) }),
			"abilities"
		);
		expect(w.find("[data-ability-lines]").text()).toContain("Reads records and runs reports");
	});

	it("never sends an ability, also for a legacy custom set", async () => {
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
		// no Switched on for a shared person: only the owner switches an agent off
		expect(w.find("[data-section='enabled']").exists()).toBe(false);
		// plain text, not disabled inputs
		expect(w.find("[data-name]").text()).toBe("Sales bot");
		expect(w.find("input.fc").exists()).toBe(false);
	});

	it("still has their own memory", async () => {
		const w = await goTo(await mountDialog({ agent: shared() }), "memory");
		expect(w.find(".memory").exists()).toBe(true);
	});
});

describe("AgentSettingsDialog computer section", () => {
	const withComputer = (extra = {}) =>
		agent({
			computer_available: true,
			logins_available: true,
			computer: false,
			computer_sites: [],
			...extra,
		});
	const sw = (w) => w.find("[data-section='computer'] .toggle");

	it("is hidden when the site has no computer", async () => {
		const w = await mountDialog({ agent: agent({ computer_available: false }) });
		expect(tabNames(w)).not.toContain("Computer");
		expect(w.find("[data-section='computer']").exists()).toBe(false);
	});

	it("a person who is not the owner has no Computer tab, logins on or off", async () => {
		for (const on of [true, false]) {
			const w = await mountDialog({
				agent: withComputer({ is_owner: false, computer: true, logins_available: on }),
			});
			expect(tabNames(w)).not.toContain("Computer");
		}
	});

	it("the Computer tab never holds the saved logins any more", async () => {
		const w = await more(
			await mountAt("computer", { agent: withComputer({ computer: true }) })
		);
		expect(w.find("[data-section='computer']").exists()).toBe(true);
		expect(w.find("[data-saved-logins]").exists()).toBe(false);
		expect(w.find("[data-add-login]").exists()).toBe(false);
		expect(api.listSiteLogins).not.toHaveBeenCalled();
	});

	it("shows the agent's real sites mode and never assumes any", async () => {
		for (const [mode, sites] of [
			["list", []],
			[undefined, []],
			["list", ["a.com"]],
		]) {
			const w = await mountAt("computer", {
				agent: withComputer({
					computer: true,
					computer_sites_mode: mode,
					computer_sites: sites,
				}),
			});
			const pressed = (m) => w.find(`[data-sites-mode='${m}']`).attributes("aria-pressed");
			expect(pressed("list")).toBe("true");
			expect(pressed("any")).toBe("false");
		}
		const any = await mountAt("computer", {
			agent: withComputer({ computer: true, computer_sites_mode: "any" }),
		});
		expect(any.find("[data-sites-mode='any']").attributes("aria-pressed")).toBe("true");
	});

	it("shows the switch and its help, and the sites field only while it is on", async () => {
		let w = await mountAt("computer", { agent: withComputer() });
		const s = w.find("[data-section='computer']");
		expect(s.text()).toContain("Give it a computer");
		expect(s.text()).toContain(
			"A private browser for the person chatting. It starts empty each time."
		);
		expect(s.text()).not.toContain("Sites it may open");
		expect(s.find("textarea").exists()).toBe(false);
		w = await mountAt("computer", {
			agent: withComputer({ computer: true, computer_sites: ["a.com", "b.com"] }),
		});
		const area = w.find("[data-section='computer'] textarea");
		expect(area.element.value).toBe("a.com\nb.com");
		expect(w.find("[data-section='computer']").text()).toContain(
			"One per line. Use *.example.com for subdomains."
		);
	});

	it("the switch rides the one Save, and nothing is sent before it", async () => {
		api.updateAgent.mockResolvedValue({ ...withComputer({ computer: true }) });
		const w = await mountAt("computer", { agent: withComputer() });
		await sw(w).setValue(true);
		expect(api.updateAgent).not.toHaveBeenCalled();
		// the server default is the list: the settings show it, never Any public website
		expect(w.find("[data-sites-mode='list']").attributes("aria-pressed")).toBe("true");
		expect(w.find("[data-section='computer'] textarea").exists()).toBe(true);
		await save(w).trigger("click");
		await flushPromises();
		expect(api.updateAgent).toHaveBeenCalledTimes(1);
		expect(api.updateAgent).toHaveBeenCalledWith("UA-1", { computer: 1 });
		expect(w.emitted("updated")).toHaveLength(1);
	});

	it("shows the refusal under the switch, on the Computer tab, and puts the switch back", async () => {
		api.updateAgent.mockRejectedValue({
			messages: ["The computer needs a Read only agent."],
		});
		const w = await mountDialog({ agent: withComputer() });
		await goTo(w, "computer");
		await sw(w).setValue(true);
		await goTo(w, "about");
		await w.find("textarea.fc").setValue("A new brief");
		await save(w).trigger("click");
		await flushPromises();
		expect(activeTab(w)).toBe("computer");
		expect(w.find("[data-tab='computer'] [data-tab-problem]").exists()).toBe(true);
		expect(w.find("[data-tab='about'] [data-tab-problem]").exists()).toBe(false);
		expect(w.find("[data-section='computer'] .err").text()).toContain(
			"The computer needs a Read only agent."
		);
		expect(sw(w).element.checked).toBe(false);
		expect(w.find("[data-section='computer'] textarea").exists()).toBe(false);
		expect(w.emitted("update:modelValue")).toBeUndefined();
	});

	it("Save sends the sites as a clean list", async () => {
		api.updateAgent.mockResolvedValue(withComputer({ computer: true }));
		const w = await mountAt("computer", {
			agent: withComputer({ computer: true, computer_sites: ["a.com"] }),
		});
		await w.find("[data-section='computer'] textarea").setValue(" a.com \n\n*.b.com\n");
		await save(w).trigger("click");
		await flushPromises();
		expect(api.updateAgent).toHaveBeenCalledWith("UA-1", {
			computer_sites: ["a.com", "*.b.com"],
		});
	});

	it("Any public website shows its help line and no list", async () => {
		const w = await mountAt("computer", {
			agent: withComputer({ computer: true, computer_sites_mode: "any" }),
		});
		const s = w.find("[data-section='computer']");
		expect(s.find("[data-sites-mode='any']").attributes("aria-pressed")).toBe("true");
		expect(s.find("[data-sites-mode='list']").attributes("aria-pressed")).toBe("false");
		expect(s.text()).toContain("Any public website");
		expect(s.find("textarea").exists()).toBe(false);
	});

	it("Only these sites shows the list and Save sends the mode and the sites", async () => {
		api.updateAgent.mockResolvedValue(withComputer({ computer: true }));
		const w = await mountAt("computer", {
			agent: withComputer({ computer: true, computer_sites_mode: "any" }),
		});
		await w.find("[data-sites-mode='list']").trigger("click");
		await w.find("[data-section='computer'] textarea").setValue("a.com\n*.b.com");
		await save(w).trigger("click");
		await flushPromises();
		expect(api.updateAgent).toHaveBeenCalledWith("UA-1", {
			computer_sites_mode: "list",
			computer_sites: ["a.com", "*.b.com"],
		});
	});

	it("going back to Any public website sends only the mode", async () => {
		api.updateAgent.mockResolvedValue(withComputer({ computer: true }));
		const w = await mountAt("computer", {
			agent: withComputer({
				computer: true,
				computer_sites_mode: "list",
				computer_sites: ["a.com"],
			}),
		});
		await w.find("[data-sites-mode='any']").trigger("click");
		await save(w).trigger("click");
		await flushPromises();
		expect(api.updateAgent).toHaveBeenCalledWith("UA-1", { computer_sites_mode: "any" });
	});

	it("opens on the Computer tab when a card asks for it, and on About otherwise", async () => {
		const w = await mountDialog({
			agent: withComputer(),
			modelValue: false,
			section: "computer",
		});
		await w.setProps({ modelValue: true });
		await flushPromises();
		expect(activeTab(w)).toBe("computer");
		expect(w.find("[data-tab-panel='computer']").exists()).toBe(true);
		await goTo(w, "telegram");
		await w.setProps({ modelValue: false, section: "" });
		await w.setProps({ modelValue: true });
		await flushPromises();
		expect(activeTab(w)).toBe("about");
	});

	it("ignores the computer section where there is no Computer tab", async () => {
		const w = await mountDialog({
			agent: agent(),
			modelValue: false,
			section: "computer",
		});
		await w.setProps({ modelValue: true });
		await flushPromises();
		expect(activeTab(w)).toBe("about");
	});

	it("keeps the rare things behind More options", async () => {
		const w = await mountAt("computer", {
			agent: withComputer({ computer: true }),
		});
		expect(w.find("[data-computer-ask]").exists()).toBe(false);
		await more(w);
		expect(w.find("[data-computer-ask]").exists()).toBe(true);
	});

	it("has no More options while the agent has no computer", async () => {
		const w = await mountAt("computer", { agent: withComputer({ computer: false }) });
		expect(w.find("[data-more-options]").exists()).toBe(false);
	});
});

describe("AgentSettingsDialog Logins tab", () => {
	const INTRO =
		"Logins this agent may use for you. Only you can see yours. The agent never sees a password.";
	const rows = [
		{
			name: "SL-1",
			host: "example.com",
			username: "ann",
			label: "",
			last_used: "",
			created: "2026-11-30 10:00:00",
			allowed: true,
			no_ask: false,
		},
	];
	const withLogins = (extra = {}) =>
		agent({ computer_available: true, logins_available: true, computer: true, ...extra });

	it("lists the viewer's own logins with Replace, Delete and Add login", async () => {
		api.listSiteLogins.mockResolvedValue(rows);
		const w = await mountAt("logins", { agent: withLogins() });
		await flushPromises();
		const panel = w.find("[data-tab-panel='logins']");
		expect(panel.text()).toContain(INTRO);
		expect(panel.findAll("[data-login-row]")).toHaveLength(1);
		expect(panel.find("[data-replace='SL-1']").exists()).toBe(true);
		expect(panel.find("[data-delete='SL-1']").exists()).toBe(true);
		expect(panel.find("[data-add-login]").exists()).toBe(true);
		// the caller's own logins, marked for THIS agent: only the agent's name goes with the call
		expect(api.listSiteLogins).toHaveBeenCalledTimes(1);
		expect(api.listSiteLogins).toHaveBeenCalledWith("UA-1");
	});

	it("a shared person sees the same tab with their own logins only", async () => {
		api.listSiteLogins.mockResolvedValue(rows);
		const w = await mountAt("logins", {
			agent: withLogins({ is_owner: false, can_edit: false }),
		});
		await flushPromises();
		const panel = w.find("[data-tab-panel='logins']");
		expect(panel.findAll("[data-login-row]")).toHaveLength(1);
		expect(panel.find("[data-add-login]").exists()).toBe(true);
		expect(api.listSiteLogins).toHaveBeenCalledWith("UA-1");
		expect(w.find("[data-settings-footer] [data-label='Save']").exists()).toBe(false);
	});

	it("says No saved logins yet. when there are none", async () => {
		const w = await mountAt("logins", { agent: withLogins() });
		await flushPromises();
		expect(w.find("[data-logins-empty]").text()).toContain("No saved logins yet");
	});

	it("while logins are off: still a tab, one line, no Add and no list call", async () => {
		const w = await mountAt("logins", { agent: withLogins({ logins_available: false }) });
		await flushPromises();
		const panel = w.find("[data-tab-panel='logins']");
		expect(panel.text()).toContain(INTRO);
		expect(panel.find("[data-logins-off]").text()).toBe(
			"Saved logins are not switched on for this site yet."
		);
		expect(panel.find("[data-add-login]").exists()).toBe(false);
		expect(api.listSiteLogins).not.toHaveBeenCalled();
	});

	it("a login saves in its own popup: Save of the settings stays off and sends nothing", async () => {
		api.saveSiteLogin.mockResolvedValue({ name: "SL-2", host: "new.test", username: "cy" });
		const w = await mountAt("logins", { agent: withLogins() });
		await flushPromises();
		await w.find("[data-add-login]").trigger("click");
		await w.find(".dialog .dialog [data-label='Site']").setValue("new.test");
		await w.find(".dialog .dialog [data-label='User name']").setValue("cy");
		await w.find(".dialog .dialog [data-label='Password']").setValue("pw-1");
		await w.find(".dialog .dialog [data-label='Save']").trigger("click");
		await flushPromises();
		expect(api.saveSiteLogin).toHaveBeenCalledTimes(1);
		expect(api.updateAgent).not.toHaveBeenCalled();
		// the Logins tab has no settings Save at all
		expect(save(w).exists()).toBe(false);
	});
});

describe("AgentSettingsDialog extras", () => {
	const extra = (w, key) => w.find(`[data-extra='${key}'] .toggle`);

	it("shows the extras, each with a line of help", async () => {
		const w = await mountAt("abilities");
		const section = w.find("[data-section='extras']");
		const text = section.text();
		expect(text).toContain("Routines");
		expect(text).not.toContain("Connected apps");
		expect(text).toContain("It can set up routines for itself in its own chat.");
		expect(text).not.toContain("Files and exports");
		expect(w.find("[data-extra='files_enabled']").exists()).toBe(false);
		expect(w.find("[data-extra='apps_enabled']").exists()).toBe(false);
		// Routines and Email (W70); Web search only while the workspace offers it
		expect(section.findAll(".toggle")).toHaveLength(2);
		expect(text).not.toMatch(/[_\u2013\u2014]/);
	});

	it("reflects what the agent has, with the defaults for an older server", async () => {
		let w = await mountAt("abilities", { agent: agent({ routines_enabled: false }) });
		expect(extra(w, "routines_enabled").element.checked).toBe(false);
		const bare = agent();
		delete bare.routines_enabled;
		delete bare.apps;
		w = await mountAt("abilities", { agent: bare });
		expect(extra(w, "routines_enabled").element.checked).toBe(true);
		expect(save(w).attributes("disabled")).toBeDefined();
	});

	it("saves a flipped switch and a ticked app in ONE update_agent call", async () => {
		api.updateAgent.mockResolvedValue(agent());
		const w = await mountAt("abilities");
		await w.find("[data-app='slack'] .check").setValue(true);
		await extra(w, "routines_enabled").setValue(false);
		await save(w).trigger("click");
		await flushPromises();
		expect(api.updateAgent).toHaveBeenCalledTimes(1);
		expect(api.updateAgent).toHaveBeenCalledWith("UA-1", {
			routines_enabled: 0,
			apps: ["gmail", "slack"],
		});
	});

	it("shows only Routines for a legacy custom set, and is locked for a person who cannot edit", async () => {
		let w = await mountAt("abilities", {
			agent: agent({ ability: "custom", ability_label: "Custom" }),
		});
		expect(w.find("[data-extra='routines_enabled']").exists()).toBe(true);
		expect(w.find("[data-section='apps']").exists()).toBe(false);
		api.listMyApps.mockClear();
		w = await mountAt("abilities", { agent: agent({ can_edit: false, is_owner: false }) });
		expect(extra(w, "routines_enabled").attributes("disabled")).toBeDefined();
		// a shared person sees the agent's apps, not their own, and cannot tick
		expect(api.listMyApps).not.toHaveBeenCalled();
		expect(w.findAll("[data-app]").map((r) => r.attributes("data-app"))).toEqual(["gmail"]);
		expect(w.find("[data-app='gmail'] .check").attributes("disabled")).toBeDefined();
	});
});

describe("AgentSettingsDialog apps", () => {
	const ticks = (w) =>
		w
			.findAll("[data-app]")
			.map((r) => [r.attributes("data-app"), r.find(".check").element.checked]);

	it("lists the owner's connected apps, one tick each, with the agent's ticked", async () => {
		const w = await mountAt("abilities");
		expect(ticks(w)).toEqual([
			["gmail", true],
			["slack", false],
		]);
		expect(w.find("[data-section='apps']").text()).toContain(
			"Tick the ones this agent may use; it uses no others."
		);
		expect(w.find("[data-section='apps']").text()).not.toMatch(/[_\u2013\u2014]/);
		expect(save(w).attributes("disabled")).toBeDefined();
	});

	it("unticking an app saves the shorter list, and ticking it back is no change", async () => {
		api.updateAgent.mockResolvedValue(agent({ apps: [] }));
		const w = await mountAt("abilities");
		await w.find("[data-app='gmail'] .check").setValue(false);
		await w.find("[data-app='gmail'] .check").setValue(true);
		expect(save(w).attributes("disabled")).toBeDefined();
		await w.find("[data-app='gmail'] .check").setValue(false);
		await save(w).trigger("click");
		await flushPromises();
		expect(api.updateAgent).toHaveBeenCalledWith("UA-1", { apps: [] });
	});

	it("an untick and re-tick in another order is no change", async () => {
		const w = await mountAt("abilities", {
			agent: agent({
				apps: [
					{ key: "gmail", label: "Gmail" },
					{ key: "slack", label: "Slack" },
				],
			}),
		});
		await w.find("[data-app='gmail'] .check").setValue(false);
		await w.find("[data-app='gmail'] .check").setValue(true);
		expect(save(w).attributes("disabled")).toBeDefined();
	});

	it("keeps an app the owner no longer has connected, marked Not connected", async () => {
		const w = await mountAt("abilities", {
			agent: agent({ apps: [{ key: "zoom", label: "Zoom" }] }),
		});
		expect(ticks(w)).toEqual([
			["gmail", false],
			["slack", false],
			["zoom", true],
		]);
		expect(w.find("[data-app='zoom'] .badge").text()).toBe("Not connected");
	});

	it("shows one Connect button in the header when apps are listed", async () => {
		const w = await mountAt("abilities", { agent: agent({ apps: [] }) });
		expect(w.find("[data-apps-empty]").exists()).toBe(false);
		expect(w.findAll("[data-label='Connect apps']").length).toBe(1);
		expect(w.find("[data-connect-apps-header]").exists()).toBe(true);
	});

	it("says there are no apps and links to the Connectors page", async () => {
		api.listMyApps.mockResolvedValue({ apps: [], catalogue_route: "" });
		const w = await mountAt("abilities", { agent: agent({ apps: [] }) });
		const empty = w.find("[data-apps-empty]");
		expect(empty.text()).toContain("No apps connected yet");
		// One Connect button only: the header one hides while the empty box shows its own.
		expect(w.findAll("[data-label='Connect apps']").length).toBe(1);
		expect(w.find("[data-connect-apps-header]").exists()).toBe(false);
		await empty.find("[data-label='Connect apps']").trigger("click");
		expect(shell.openSettings).toHaveBeenCalledWith("connectors", { browse: true });
		expect(w.emitted("update:modelValue").at(-1)).toEqual([false]);
	});
});

describe("AgentSettingsDialog web search", () => {
	const extra = (w, key) => w.find(`[data-extra='${key}'] .toggle`);

	it("shows Web search with its line of help only while the workspace offers it", async () => {
		let w = await mountAt("abilities");
		expect(w.find("[data-extra='web_enabled']").exists()).toBe(false);
		w = await mountAt("abilities", {
			agent: agent({ web_available: true, web_enabled: true }),
		});
		const row = w.find("[data-extra='web_enabled']");
		expect(row.exists()).toBe(true);
		expect(row.text()).toContain("Web search");
		expect(row.text()).toContain("It can search the web and read public pages.");
		expect(row.text()).not.toMatch(/[_\u2013\u2014]/);
		expect(extra(w, "web_enabled").element.checked).toBe(true);
		expect(w.find("[data-section='extras']").findAll(".toggle")).toHaveLength(3);
	});

	it("is on for an older server without the key, and a turn off is saved as web_enabled 0", async () => {
		const bare = agent({ web_available: true });
		delete bare.web_enabled;
		api.updateAgent.mockResolvedValue(agent({ web_available: true, web_enabled: false }));
		const w = await mountAt("abilities", { agent: bare });
		expect(extra(w, "web_enabled").element.checked).toBe(true);
		expect(save(w).attributes("disabled")).toBeDefined();
		await extra(w, "web_enabled").setValue(false);
		await save(w).trigger("click");
		await flushPromises();
		expect(api.updateAgent).toHaveBeenCalledWith("UA-1", { web_enabled: 0 });
	});

	it("is a switch of a legacy custom set too, and locked for a person who cannot edit", async () => {
		let w = await mountAt("abilities", {
			agent: agent({ ability: "custom", ability_label: "Custom", web_available: true }),
		});
		expect(w.find("[data-extra='web_enabled']").exists()).toBe(true);
		expect(w.find("[data-extra='files_enabled']").exists()).toBe(false);
		w = await mountAt("abilities", {
			agent: agent({ can_edit: false, is_owner: false, web_available: true }),
		});
		expect(extra(w, "web_enabled").attributes("disabled")).toBeDefined();
	});
});

describe("AgentSettingsDialog email", () => {
	const extra = (w, key) => w.find(`[data-extra='${key}'] .toggle`);
	const NOT_SET_UP = "Email is not set up on this site yet";

	it("shows Email off by default with its line of help, also for an older server", async () => {
		const bare = agent();
		delete bare.email_enabled;
		const w = await mountAt("abilities", { agent: bare });
		const row = w.find("[data-extra='email_enabled']");
		expect(row.exists()).toBe(true);
		expect(row.text()).toContain("Email");
		expect(row.text()).toContain("It can send emails. Each one asks you first.");
		expect(row.text()).not.toMatch(/[_\u2013\u2014]/);
		expect(extra(w, "email_enabled").element.checked).toBe(false);
		expect(save(w).attributes("disabled")).toBeDefined();
	});

	it("saves a turn on as email_enabled 1", async () => {
		api.updateAgent.mockResolvedValue(agent({ email_enabled: true }));
		const w = await mountAt("abilities");
		await extra(w, "email_enabled").setValue(true);
		await save(w).trigger("click");
		await flushPromises();
		expect(api.updateAgent).toHaveBeenCalledWith("UA-1", { email_enabled: 1 });
	});

	it("says so in plain words when it is on and no outgoing account can send", async () => {
		let w = await mountAt("abilities", {
			agent: agent({ email_enabled: true, email_ready: false }),
		});
		expect(w.find("[data-extra='email_enabled'] [data-extra-note]").text()).toContain(
			NOT_SET_UP
		);
		// off: nothing to warn about
		w = await mountAt("abilities", {
			agent: agent({ email_enabled: false, email_ready: false }),
		});
		expect(w.find("[data-extra-note]").exists()).toBe(false);
		// ready, or an older server without the key: no line
		w = await mountAt("abilities", {
			agent: agent({ email_enabled: true, email_ready: true }),
		});
		expect(w.find("[data-extra-note]").exists()).toBe(false);
		w = await mountAt("abilities", { agent: agent({ email_enabled: true }) });
		expect(w.find("[data-extra-note]").exists()).toBe(false);
	});

	it("is not offered to a legacy custom set, and is locked for a person who cannot edit", async () => {
		let w = await mountAt("abilities", {
			agent: agent({ ability: "custom", ability_label: "Custom" }),
		});
		expect(w.find("[data-extra='email_enabled']").exists()).toBe(false);
		w = await mountAt("abilities", { agent: agent({ can_edit: false, is_owner: false }) });
		expect(extra(w, "email_enabled").attributes("disabled")).toBeDefined();
	});
});

describe("AgentSettingsDialog ask before opening the computer", () => {
	const computerAgent = (extra = {}) =>
		agent({
			computer_available: true,
			computer: true,
			computer_ask_first: false,
			computer_sites: [],
			...extra,
		});
	const askSwitch = (w) => w.find("[data-computer-ask] .toggle");

	it("is off by default and saved with Save as computer_ask_first", async () => {
		api.updateAgent.mockResolvedValue(computerAgent({ computer_ask_first: true }));
		const w = await more(await mountAt("computer", { agent: computerAgent() }));
		expect(w.find("[data-computer-ask]").text()).toContain("Ask before opening the computer");
		expect(askSwitch(w).element.checked).toBe(false);
		await askSwitch(w).setValue(true);
		await save(w).trigger("click");
		await flushPromises();
		expect(api.updateAgent).toHaveBeenCalledWith("UA-1", { computer_ask_first: 1 });
	});

	it("reflects an agent that asks first, and hides when the agent has no computer", async () => {
		let w = await more(
			await mountAt("computer", { agent: computerAgent({ computer_ask_first: true }) })
		);
		expect(askSwitch(w).element.checked).toBe(true);
		w = await mountAt("computer", { agent: computerAgent({ computer: false }) });
		expect(w.find("[data-computer-ask]").exists()).toBe(false);
	});
});

describe("AgentSettingsDialog use the computer in routines", () => {
	const computerAgent = (extra = {}) =>
		agent({
			computer_available: true,
			computer: true,
			computer_in_routines: false,
			computer_sites: [],
			...extra,
		});
	const routinesSwitch = (w) => w.find("[data-computer-routines] .toggle");

	it("is off by default and saved with Save as computer_in_routines", async () => {
		api.updateAgent.mockResolvedValue(computerAgent({ computer_in_routines: true }));
		const w = await more(await mountAt("computer", { agent: computerAgent() }));
		expect(w.find("[data-computer-routines]").text()).toContain(
			"Use the computer in routines"
		);
		expect(routinesSwitch(w).element.checked).toBe(false);
		await routinesSwitch(w).setValue(true);
		await save(w).trigger("click");
		await flushPromises();
		expect(api.updateAgent).toHaveBeenCalledWith("UA-1", { computer_in_routines: 1 });
	});

	it("reflects an agent that has it on, and hides when the agent has no computer", async () => {
		let w = await more(
			await mountAt("computer", { agent: computerAgent({ computer_in_routines: true }) })
		);
		expect(routinesSwitch(w).element.checked).toBe(true);
		w = await mountAt("computer", { agent: computerAgent({ computer: false }) });
		expect(w.find("[data-computer-routines]").exists()).toBe(false);
	});
});

describe("AgentSettingsDialog Telegram section", () => {
	const withBot = (telegram = {}, extra = {}) =>
		agent({
			telegram: {
				enabled: false,
				bot_username: "",
				linked: false,
				token_set: false,
				...telegram,
			},
			...extra,
		});
	const sec = (w) => w.find("[data-section='telegram']");
	const sw = (w) => sec(w).find(".toggle");
	const TOKEN = "123456789:AAH" + "x".repeat(32);

	it("has the switch and, only while it is on, the token field and the read only line", async () => {
		const w = await mountAt("telegram", { agent: withBot() });
		expect(sec(w).text()).toContain("Chat with it on Telegram");
		expect(sec(w).find("input.fc").exists()).toBe(false);
		expect(w.text()).not.toContain("only read");
		await sw(w).setValue(true);
		const field = sec(w).find("input.fc");
		expect(field.attributes("type")).toBe("password");
		expect(field.attributes("data-label")).toBe("Bot token");
		expect(sec(w).text()).toContain("Paste the token from BotFather. It is stored encrypted.");
		expect(sec(w).text()).toContain(
			"Each person links their own Telegram once, from the panel."
		);
	});

	it("is the owner's: a shared person has no Telegram section", async () => {
		const w = await mountDialog({
			agent: withBot({ enabled: true }, { is_owner: false, can_edit: false }),
		});
		expect(sec(w).exists()).toBe(false);
		expect(tabNames(w)).not.toContain("Telegram");
	});

	it("saves the switch and the token in the one update_agent call", async () => {
		api.updateAgent.mockResolvedValue(withBot({ enabled: true, token_set: true }));
		const w = await mountAt("telegram", { agent: withBot() });
		await sw(w).setValue(true);
		expect(save(w).attributes("disabled")).toBeUndefined();
		await sec(w).find("input.fc").setValue(`  ${TOKEN} `);
		await save(w).trigger("click");
		await flushPromises();
		expect(api.updateAgent).toHaveBeenCalledTimes(1);
		expect(api.updateAgent).toHaveBeenCalledWith("UA-1", {
			telegram_enabled: 1,
			telegram_bot_token: TOKEN,
		});
		expect(w.emitted("updated")).toBeTruthy();
	});

	it("shows 'A token is saved' with Replace and never renders the token", async () => {
		const w = await mountAt("telegram", {
			agent: withBot({ enabled: true, token_set: true }),
		});
		expect(sec(w).find("[data-token-saved]").text()).toContain("A token is saved");
		expect(sec(w).find("input.fc").exists()).toBe(false);
		expect(w.html()).not.toContain(TOKEN);
		expect(save(w).attributes("disabled")).toBeDefined();
		await sec(w).find("[data-label='Replace']").trigger("click");
		const field = sec(w).find("input.fc");
		expect(field.element.value).toBe("");
		expect(field.attributes("type")).toBe("password");
		api.updateAgent.mockResolvedValue(withBot({ enabled: true, token_set: true }));
		await field.setValue(TOKEN);
		await save(w).trigger("click");
		await flushPromises();
		expect(api.updateAgent).toHaveBeenCalledWith("UA-1", { telegram_bot_token: TOKEN });
	});

	it("switching on with a saved token sends only the switch", async () => {
		api.updateAgent.mockResolvedValue(withBot({ enabled: true, token_set: true }));
		const w = await mountAt("telegram", {
			agent: withBot({ enabled: false, token_set: true }),
		});
		await sw(w).setValue(true);
		expect(sec(w).find("[data-token-saved]").exists()).toBe(true);
		await save(w).trigger("click");
		await flushPromises();
		expect(api.updateAgent).toHaveBeenCalledWith("UA-1", { telegram_enabled: 1 });
	});

	it("switching off sends only the switch, even with a half typed token", async () => {
		api.updateAgent.mockResolvedValue(withBot());
		const w = await mountAt("telegram", {
			agent: withBot({ enabled: true, token_set: false }),
		});
		await sec(w).find("input.fc").setValue(TOKEN);
		await sw(w).setValue(false);
		await save(w).trigger("click");
		await flushPromises();
		expect(api.updateAgent).toHaveBeenCalledWith("UA-1", { telegram_enabled: 0 });
	});

	it("shows the server's plain refusal and stays open", async () => {
		api.updateAgent.mockRejectedValue({
			messages: ["The Telegram bot token is not valid. Copy it again from BotFather."],
		});
		const w = await mountAt("telegram", { agent: withBot() });
		await sw(w).setValue(true);
		await sec(w).find("input.fc").setValue("nope");
		await save(w).trigger("click");
		await flushPromises();
		expect(w.find(".err").text()).toContain("The Telegram bot token is not valid.");
		expect(w.emitted("update:modelValue")).toBeUndefined();
	});

	it("shows the runtime's sentence when this server cannot run the bot", async () => {
		const message =
			"This workspace's server cannot run Telegram bots for agents yet. Turn off Telegram for this agent, or ask support to update the server.";
		const w = await mountAt("telegram", {
			agent: withBot(
				{ enabled: true, token_set: true },
				{ sync: { status: "Failed", error: "user_agent_telegram_unsupported", message } }
			),
		});
		expect(sec(w).find(".err").text()).toBe(message);
		const other = await mountAt("telegram", {
			agent: withBot(
				{ enabled: true, token_set: true },
				{ sync: { status: "Failed", error: "runtime_missing", message: "Retry." } }
			),
		});
		expect(sec(other).find(".err").exists()).toBe(false);
	});

	it("after a save that turns the bot on, says so when the runtime refuses it", async () => {
		const message = "This workspace's server cannot run Telegram bots for agents yet.";
		api.updateAgent.mockResolvedValue(withBot({ enabled: true, token_set: true }));
		syncLoop.waitForAgentSync.mockImplementation(async (_fetch, { onAgent }) => {
			onAgent(
				withBot(
					{ enabled: true, token_set: true },
					{
						sync: {
							status: "Failed",
							error: "user_agent_telegram_unsupported",
							message,
						},
					}
				)
			);
			return "failed";
		});
		const toasts = await import("./frappeUiStubs.js");
		const spy = vi.spyOn(toasts.toast, "error");
		const w = await mountAt("telegram", { agent: withBot({ token_set: true }) });
		await sw(w).setValue(true);
		await save(w).trigger("click");
		await flushPromises();
		expect(syncLoop.waitForAgentSync).toHaveBeenCalledTimes(1);
		expect(spy).toHaveBeenCalledWith(message);
	});

	it("a save that does not touch Telegram does not wait for the runtime", async () => {
		api.updateAgent.mockResolvedValue(agent());
		const w = await mountDialog({ agent: withBot() });
		await w.find("textarea.fc").setValue("x");
		await save(w).trigger("click");
		await flushPromises();
		expect(syncLoop.waitForAgentSync).not.toHaveBeenCalled();
	});
});

describe("AgentSettingsDialog one Save across tabs", () => {
	it("sends the changed fields of every tab in ONE call, and only those", async () => {
		api.updateAgent.mockResolvedValue(agent());
		const w = await mountDialog({
			agent: agent({ computer_available: true, computer: true }),
		});
		await w.find("textarea.fc").setValue("Brief 2");
		await goTo(w, "abilities");
		await w.find("[data-app='gmail'] .check").setValue(false);
		await goTo(w, "computer");
		await w.find("[data-sites-mode='any']").trigger("click");
		await goTo(w, "telegram");
		await w.find("[data-section='telegram'] .toggle").setValue(true);
		await w.find("[data-section='telegram'] input.fc").setValue("123:abc");
		await save(w).trigger("click");
		await flushPromises();
		expect(api.updateAgent).toHaveBeenCalledTimes(1);
		expect(api.updateAgent).toHaveBeenCalledWith("UA-1", {
			instructions: "Brief 2",
			apps: [],
			computer_sites_mode: "any",
			telegram_enabled: 1,
			telegram_bot_token: "123:abc",
		});
	});

	it("keeps what was typed on another tab while switching tabs", async () => {
		const w = await mountDialog();
		await w.find("textarea.fc").setValue("Typed");
		await goTo(w, "abilities");
		await goTo(w, "about");
		expect(w.find("textarea.fc").element.value).toBe("Typed");
	});

	it("puts a refused Telegram token on the Telegram tab and selects it", async () => {
		api.updateAgent.mockRejectedValue({ messages: ["The token is not valid."] });
		const w = await mountDialog();
		await w.find("textarea.fc").setValue("x");
		await goTo(w, "telegram");
		await w.find("[data-section='telegram'] .toggle").setValue(true);
		await w.find("[data-section='telegram'] input.fc").setValue("nope");
		await goTo(w, "about");
		await save(w).trigger("click");
		await flushPromises();
		expect(activeTab(w)).toBe("telegram");
		expect(w.find("[data-section='telegram'] .err").text()).toContain("not valid");
		expect(w.find("[data-tab='telegram'] [data-tab-problem]").exists()).toBe(true);
	});

	it("a refusal with only About fields stays on About", async () => {
		api.updateAgent.mockRejectedValue({ messages: ["Nope."] });
		const w = await mountDialog();
		await goTo(w, "abilities");
		await w.find("[data-app='gmail'] .check").setValue(false);
		await goTo(w, "about");
		await w.find("textarea.fc").setValue("x");
		await save(w).trigger("click");
		await flushPromises();
		// the extras tab has a change too and is checked before About
		expect(activeTab(w)).toBe("abilities");
		expect(w.find("[data-section='abilities'] .err").text()).toContain("Nope.");
	});

	it("Enter in the token field submits nothing", async () => {
		const w = await mountAt("telegram", { agent: agent() });
		await w.find("[data-section='telegram'] .toggle").setValue(true);
		await w.find("[data-section='telegram'] input.fc").trigger("keydown", { key: "Enter" });
		expect(api.updateAgent).not.toHaveBeenCalled();
	});
});

describe("AgentSettingsDialog Telegram groups", () => {
	const withGroups = (telegram = {}) =>
		agent({
			telegram: {
				enabled: true,
				bot_username: "f0_bot",
				linked: true,
				token_set: true,
				groups_enabled: false,
				groups_offered: true,
				groups: [],
				...telegram,
			},
		});
	const sec = (w) => w.find("[data-section='telegram']");
	const groupSwitch = (w) => sec(w).find("[data-groups-switch] .toggle");

	it("shows no group switch while the site offers no groups", async () => {
		const w = await mountAt("telegram", { agent: withGroups({ groups_offered: false }) });
		expect(sec(w).find("[data-groups-switch]").exists()).toBe(false);
	});

	it("has the switch with its help and saves it in update_agent", async () => {
		api.updateAgent.mockResolvedValue(withGroups({ groups_enabled: true }));
		const w = await mountAt("telegram", { agent: withGroups() });
		expect(sec(w).text()).toContain("Use this agent in Telegram groups");
		expect(sec(w).text()).toContain(
			"It answers when mentioned. Other people's ERP questions ask you first."
		);
		await groupSwitch(w).setValue(true);
		expect(sec(w).find("[data-group-hint]").text()).toContain("No groups yet.");
		expect(sec(w).find("[data-group-hint]").text()).toContain(
			"Add the bot to a group, then in the group send: @f0_bot /group on"
		);
		await save(w).trigger("click");
		await flushPromises();
		expect(api.updateAgent).toHaveBeenCalledWith("UA-1", { telegram_groups: 1 });
	});

	it("lists the registered groups by title and removes one at once", async () => {
		api.removeChannelGroup.mockReset();
		api.removeChannelGroup.mockResolvedValue({ removed: true });
		const w = await mountAt("telegram", {
			agent: withGroups({
				groups_enabled: true,
				groups: [
					{ name: "g1", title: "Sales team" },
					{ name: "g2", title: "Stores" },
				],
			}),
		});
		const list = () => sec(w).find("[data-group-list]");
		expect(list().text()).toContain("Sales team");
		expect(list().text()).toContain("Stores");
		await list().find("[data-label='Remove']").trigger("click");
		await flushPromises();
		expect(api.removeChannelGroup).toHaveBeenCalledWith("UA-1", "g1");
		expect(list().text()).not.toContain("Sales team");
		expect(list().text()).toContain("Stores");
		expect(api.updateAgent).not.toHaveBeenCalled();
		expect(sec(w).find("[data-group-hint]").text()).not.toContain("No groups yet.");
		expect(sec(w).find("[data-group-hint]").text()).toContain("@f0_bot /group on");
	});

	it("never builds the hint from an unsafe bot name", async () => {
		const w = await mountAt("telegram", {
			agent: withGroups({ groups_enabled: true, bot_username: "<b>x</b>" }),
		});
		expect(sec(w).find("[data-group-hint]").text()).toContain("@your_bot /group on");
	});
});

describe("AgentSettingsDialog bot name", () => {
	const tg = (telegram) =>
		agent({ telegram: { enabled: true, bot_username: "f0_bot", linked: true, ...telegram } });
	const sec = (w) => w.find("[data-section='telegram']");

	it("tells the owner to give the bot the agent's name next to the token field", async () => {
		const w = await mountAt("telegram", { agent: tg({ token_set: false }) });
		expect(sec(w).find("[data-bot-name-help]").text()).toContain(
			"Give the bot the same name as this agent in BotFather, so people know who they are talking to."
		);
	});

	it("shows the bot's name on Telegram with its @username, read only", async () => {
		const w = await mountAt("telegram", {
			agent: tg({ token_set: true, bot_name: "Sales Helper" }),
		});
		expect(sec(w).find("[data-bot-name]").text()).toBe(
			"Bot name on Telegram: Sales Helper (@f0_bot)"
		);
		const none = await mountAt("telegram", { agent: tg({ token_set: true, bot_name: "" }) });
		expect(sec(none).find("[data-bot-name]").exists()).toBe(false);
	});
});

describe("AgentSettingsDialog skills", () => {
	const skills = [
		{ name: "payment-reminder", description: "How to word a payment reminder." },
		{ name: "gst-check", description: "Check a GST invoice before it goes out." },
	];

	it("lists the agent's own skills with their descriptions, read-only", async () => {
		const w = await mountAt("abilities", { agent: agent({ skills }) });
		const section = w.find("[data-section='skills']");
		expect(section.exists()).toBe(true);
		expect(section.text()).toContain("Skills");
		expect(section.findAll("[data-skill]").map((r) => r.attributes("data-skill"))).toEqual([
			"payment-reminder",
			"gst-check",
		]);
		expect(section.text()).toContain("How to word a payment reminder.");
		expect(section.find("button").exists()).toBe(false);
		expect(section.find("input").exists()).toBe(false);
	});

	it("shows the same list to a shared person who cannot edit", async () => {
		const w = await mountAt("abilities", {
			agent: agent({ skills, can_edit: false, is_owner: false }),
		});
		expect(w.findAll("[data-skill]")).toHaveLength(2);
	});

	it("hides the section when the agent has no skills", async () => {
		expect(
			(await mountAt("abilities", { agent: agent({ skills: [] }) }))
				.find("[data-section='skills']")
				.exists()
		).toBe(false);
		expect((await mountAt("abilities")).find("[data-section='skills']").exists()).toBe(false);
	});

	it("shows the grey Draft badge in the header of an owner's draft only", async () => {
		const w = await mountDialog({ agent: agent({ draft: true }) });
		expect(w.find("[data-draft-badge]").text()).toBe("Draft");
		const live = await mountDialog();
		expect(live.find("[data-draft-badge]").exists()).toBe(false);
	});
});

describe("AgentSettingsDialog money cap", () => {
	const input = (w) => w.find("input[data-money-cap]");

	it("shows the saved value, and nothing to a shared person", async () => {
		const w = await mountAt("abilities", { agent: agent({ money_cap: 500 }) });
		expect(input(w).element.value).toBe("500");
		const shared = await mountAt("abilities", {
			agent: agent({ money_cap: 0, is_owner: false, can_edit: false }),
		});
		expect(input(shared).exists()).toBe(false);
	});

	it("sends the changed value, and an empty input as 0", async () => {
		api.updateAgent.mockResolvedValue(agent({ money_cap: 750 }));
		const w = await mountAt("abilities", { agent: agent({ money_cap: 500 }) });
		await input(w).setValue("750");
		await save(w).trigger("click");
		await flushPromises();
		expect(api.updateAgent).toHaveBeenCalledWith("UA-1", { money_cap: 750 });
		api.updateAgent.mockClear();
		const w2 = await mountAt("abilities", { agent: agent({ money_cap: 500 }) });
		await input(w2).setValue("");
		await save(w2).trigger("click");
		await flushPromises();
		expect(api.updateAgent).toHaveBeenCalledWith("UA-1", { money_cap: 0 });
	});

	it("does not send it when unchanged", async () => {
		api.updateAgent.mockResolvedValue(agent());
		const w = await mountAt("abilities", { agent: agent({ money_cap: 500 }) });
		await w.find("[data-tab='about']").trigger("click");
		await w.find("input[data-label='Name']").setValue("New name");
		await save(w).trigger("click");
		await flushPromises();
		expect(api.updateAgent).toHaveBeenCalledWith("UA-1", { agent_name: "New name" });
	});
});

describe("AgentSettingsDialog teammates", () => {
	const mode = (w) => w.find("[data-teammates-mode]");
	const tick = (w, name) => w.find(`[data-teammate='${name}'] input`);

	it("opens on Any agent by default, and Only these lists the owner's other live agents", async () => {
		const w = await mountAt("abilities");
		expect(mode(w).element.value).toBe("Any agent I can use");
		await mode(w).setValue("Only these");
		expect(w.findAll("[data-teammate]").map((r) => r.attributes("data-teammate"))).toEqual([
			"UA-2",
		]);
	});

	it("shows nothing of it to a shared person", async () => {
		const w = await mountAt("abilities", {
			agent: agent({ is_owner: false, can_edit: false }),
		});
		expect(w.find("[data-section='teammates']").exists()).toBe(false);
	});

	it("sends the picked list, and the switch for being asked", async () => {
		api.updateAgent.mockResolvedValue(agent());
		const w = await mountAt("abilities", { agent: agent({ teammates_mode: "Only these" }) });
		await tick(w, "UA-2").setValue(true);
		await w.find("[data-can-be-asked] input, input[data-can-be-asked]").setValue(false);
		await save(w).trigger("click");
		await flushPromises();
		expect(api.updateAgent).toHaveBeenCalledWith("UA-1", {
			teammates_json: ["UA-2"],
			can_be_asked: 0,
		});
	});

	it("sends the mode alone for Any agent, with no list", async () => {
		api.updateAgent.mockResolvedValue(agent());
		const stored = agent({ teammates_mode: "Only these", teammates: ["UA-2"] });
		const w = await mountAt("abilities", { agent: stored });
		await mode(w).setValue("Any agent I can use");
		await save(w).trigger("click");
		await flushPromises();
		expect(api.updateAgent).toHaveBeenCalledWith("UA-1", {
			teammates_mode: "Any agent I can use",
		});
		expect(w.find("[data-teammate]").exists()).toBe(false);
	});
});

describe("AgentSettingsDialog Telegram changes", () => {
	const withChanges = (telegram = {}) =>
		agent({
			telegram: {
				enabled: true,
				bot_username: "f0_bot",
				linked: true,
				token_set: true,
				changes: false,
				changes_offered: true,
				...telegram,
			},
		});
	const row = (w) => w.find("[data-section='telegram'] [data-changes-switch] .toggle");

	it("is shown only while the site offers it, and saves telegram_changes", async () => {
		const hidden = await mountAt("telegram", {
			agent: withChanges({ changes_offered: false }),
		});
		expect(hidden.find("[data-changes-row]").exists()).toBe(false);
		api.updateAgent.mockResolvedValue(withChanges({ changes: true }));
		const w = await mountAt("telegram", { agent: withChanges() });
		expect(w.find("[data-changes-row]").text()).toContain("Approve changes on Telegram");
		await row(w).setValue(true);
		await save(w).trigger("click");
		await flushPromises();
		expect(api.updateAgent).toHaveBeenCalledWith("UA-1", { telegram_changes: 1 });
	});
});
