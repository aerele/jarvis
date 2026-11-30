import { describe, it, expect, vi, beforeEach } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";

const api = vi.hoisted(() => ({
	updateAgent: vi.fn(),
	listModels: vi.fn(),
	listSiteLogins: vi.fn(),
	deleteSiteLogin: vi.fn(),
	saveSiteLogin: vi.fn(),
}));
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
	abilities: ["Reads records and runs reports"],
	routines_enabled: true,
	apps_enabled: true,
	files_enabled: false,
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
	api.listSiteLogins.mockReset();
	api.listSiteLogins.mockResolvedValue([]);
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
			"Extras",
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
		await w.find("[data-section='enabled'] input.toggle").setValue(false);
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
		expect(w.find("[data-ability-lines]").text()).toContain("Reads records and runs reports");
	});

	it("does not show the stored lines under a choice that is not saved yet", async () => {
		const w = await mountDialog();
		const lines = () => w.findAll("[data-ability-lines] li").map((l) => l.text());
		const stored = lines();
		await w.find("[data-ability='change']").trigger("click");
		// the chosen option's own short list, not the stored lines of the saved level
		expect(lines()).not.toEqual(stored);
		expect(lines().at(-1)).toBe("Asks you before it changes anything");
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
		expect(w.find("[data-section='computer']").exists()).toBe(false);
	});

	it("a person who is not the owner sees only their saved logins, no switch and no sites", async () => {
		const w = await mountDialog({ agent: withComputer({ is_owner: false, computer: true }) });
		const s = w.find("[data-section='computer']");
		expect(s.find("[data-saved-logins]").exists()).toBe(true);
		expect(s.find(".toggle").exists()).toBe(false);
		expect(s.find("[data-sites-mode]").exists()).toBe(false);
	});

	it("a person who is not the owner sees no Computer section when logins are off", async () => {
		const w = await mountDialog({
			agent: withComputer({ is_owner: false, computer: true, logins_available: false }),
		});
		expect(w.find("[data-section='computer']").exists()).toBe(false);
	});

	it("hides Saved logins and Add a login while the operator has logins off", async () => {
		const w = await mountDialog({
			agent: withComputer({ logins_available: false, computer: true }),
		});
		expect(w.find("[data-section='computer']").exists()).toBe(true);
		expect(w.find("[data-saved-logins]").exists()).toBe(false);
		expect(w.find("[data-add-login]").exists()).toBe(false);
		expect(w.text()).not.toContain("Saved logins");
		expect(api.listSiteLogins).not.toHaveBeenCalled();
	});

	it("shows the agent's real sites mode and never assumes any", async () => {
		for (const [mode, sites] of [
			["list", []],
			[undefined, []],
			["list", ["a.com"]],
		]) {
			const w = await mountDialog({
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
		const any = await mountDialog({
			agent: withComputer({ computer: true, computer_sites_mode: "any" }),
		});
		expect(any.find("[data-sites-mode='any']").attributes("aria-pressed")).toBe("true");
	});

	it("shows the switch and its help, and the sites field only while it is on", async () => {
		let w = await mountDialog({ agent: withComputer() });
		const s = w.find("[data-section='computer']");
		expect(s.find("h3").text()).toBe("Computer");
		expect(s.text()).toContain("Give this agent a computer");
		expect(s.text()).toContain(
			"A private browser and command line for the person chatting. It starts empty each time."
		);
		expect(s.find("textarea").exists()).toBe(false);
		w = await mountDialog({
			agent: withComputer({ computer: true, computer_sites: ["a.com", "b.com"] }),
		});
		const area = w.find("[data-section='computer'] textarea");
		expect(area.element.value).toBe("a.com\nb.com");
		expect(w.find("[data-section='computer']").text()).toContain(
			"Only these sites open. Use *.example.com for subdomains."
		);
	});

	it("the switch saves at once through update_agent", async () => {
		api.updateAgent.mockResolvedValue({ ...withComputer({ computer: true }) });
		const w = await mountDialog({ agent: withComputer() });
		await sw(w).setValue(true);
		await flushPromises();
		expect(api.updateAgent).toHaveBeenCalledWith("UA-1", { computer: 1 });
		expect(w.emitted("updated")).toHaveLength(1);
		// the server default is the list: the settings show it, never Any public website
		expect(w.find("[data-sites-mode='list']").attributes("aria-pressed")).toBe("true");
		expect(w.find("[data-section='computer'] textarea").exists()).toBe(true);
	});

	it("shows the refusal under the switch and puts the switch back", async () => {
		api.updateAgent.mockRejectedValue({
			messages: ["The computer needs a Read only agent."],
		});
		const w = await mountDialog({ agent: withComputer() });
		await sw(w).setValue(true);
		await flushPromises();
		expect(w.find("[data-section='computer'] .err").text()).toContain(
			"The computer needs a Read only agent."
		);
		expect(sw(w).element.checked).toBe(false);
		expect(w.find("[data-section='computer'] textarea").exists()).toBe(false);
	});

	it("Save sends the sites as a clean list", async () => {
		api.updateAgent.mockResolvedValue(withComputer({ computer: true }));
		const w = await mountDialog({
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
		const w = await mountDialog({
			agent: withComputer({ computer: true, computer_sites_mode: "any" }),
		});
		const s = w.find("[data-section='computer']");
		expect(s.find("[data-sites-mode='any']").attributes("aria-pressed")).toBe("true");
		expect(s.find("[data-sites-mode='list']").attributes("aria-pressed")).toBe("false");
		expect(s.text()).toContain("Any public website");
		expect(s.text()).toContain(
			"The agent can open any public site. You confirm each time it opens the computer."
		);
		expect(s.find("textarea").exists()).toBe(false);
	});

	it("Only these sites shows the list and Save sends the mode and the sites", async () => {
		api.updateAgent.mockResolvedValue(withComputer({ computer: true }));
		const w = await mountDialog({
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
		const w = await mountDialog({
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

	it("scrolls to the section when opened from the card", async () => {
		const scroll = vi.fn();
		Element.prototype.scrollIntoView = scroll;
		const w = await mountDialog({
			agent: withComputer(),
			modelValue: false,
			section: "computer",
		});
		await w.setProps({ modelValue: true });
		await flushPromises();
		expect(scroll).toHaveBeenCalled();
	});
});

describe("AgentSettingsDialog extras", () => {
	const extra = (w, key) => w.find(`[data-extra='${key}'] .toggle`);

	it("shows the three extras under one heading, each with a line of help", async () => {
		const w = await mountDialog();
		const section = w.find("[data-section='extras']");
		expect(section.find("h3").text()).toBe("Extras");
		const text = section.text();
		for (const label of ["Routines", "Connected apps", "Files and exports"]) {
			expect(text).toContain(label);
		}
		expect(text).toContain("It can set up routines for itself in its own chat.");
		expect(text).toContain("It can use the apps you have connected.");
		expect(text).toContain("It can read uploaded files and make Excel and PDF files.");
		expect(section.findAll(".toggle")).toHaveLength(3);
		expect(text).not.toMatch(/[_\u2013\u2014]/);
	});

	it("reflects what the agent has, with the defaults for an older server", async () => {
		let w = await mountDialog({
			agent: agent({ routines_enabled: false, apps_enabled: true, files_enabled: true }),
		});
		expect(extra(w, "routines_enabled").element.checked).toBe(false);
		expect(extra(w, "apps_enabled").element.checked).toBe(true);
		expect(extra(w, "files_enabled").element.checked).toBe(true);
		const bare = agent();
		delete bare.routines_enabled;
		delete bare.apps_enabled;
		delete bare.files_enabled;
		w = await mountDialog({ agent: bare });
		expect(extra(w, "routines_enabled").element.checked).toBe(true);
		expect(extra(w, "apps_enabled").element.checked).toBe(true);
		expect(extra(w, "files_enabled").element.checked).toBe(false);
		expect(save(w).attributes("disabled")).toBeDefined();
	});

	it("saves a flipped switch with the other changes in ONE update_agent call", async () => {
		api.updateAgent.mockResolvedValue(agent({ files_enabled: true }));
		const w = await mountDialog();
		await extra(w, "files_enabled").setValue(true);
		await extra(w, "routines_enabled").setValue(false);
		await save(w).trigger("click");
		await flushPromises();
		expect(api.updateAgent).toHaveBeenCalledTimes(1);
		expect(api.updateAgent).toHaveBeenCalledWith("UA-1", {
			routines_enabled: 0,
			files_enabled: 1,
		});
	});

	it("is hidden for a custom set and locked for a person who cannot edit", async () => {
		let w = await mountDialog({
			agent: agent({ ability: "custom", ability_label: "Custom" }),
		});
		expect(w.find("[data-section='extras']").exists()).toBe(false);
		w = await mountDialog({ agent: agent({ can_edit: false, is_owner: false }) });
		expect(
			w.find("[data-extra='files_enabled'] .toggle").attributes("disabled")
		).toBeDefined();
	});
});
