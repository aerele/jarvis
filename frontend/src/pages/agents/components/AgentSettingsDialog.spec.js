import { describe, it, expect, vi, beforeEach } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";

const api = vi.hoisted(() => ({
	updateAgent: vi.fn(),
	listModels: vi.fn(),
	listSiteLogins: vi.fn(),
	getAgent: vi.fn(),
	deleteSiteLogin: vi.fn(),
	saveSiteLogin: vi.fn(),
}));
vi.mock("@/api/agentsFramework", () => api);
vi.mock("frappe-ui", async () => (await import("./frappeUiStubs.js")).stubs);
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
	avatar: { shape: "circle", color: "#2563eb" },
	model_ref: "",
	ability: "change",
	ability_label: "Standard",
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
	api.getAgent.mockReset();
	syncLoop.waitForAgentSync.mockReset();
	syncLoop.waitForAgentSync.mockResolvedValue("ready");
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
			"Telegram",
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
	it("shows the agent's plain lines and no level choice", async () => {
		const w = await mountDialog();
		expect(w.find("[data-ability-lines]").text()).toContain("Reads records and runs reports");
		expect(w.find("[data-ability]").exists()).toBe(false);
		expect(w.text()).not.toContain("Read only");
		expect(w.text()).not.toContain("Can make changes");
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
		// no Enabled switch for a shared person: only the owner switches an agent off
		expect(headings(w)).not.toContain("Enabled");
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
		expect(s.text()).toContain("The agent can open any public site.");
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

	it("shows only Routines for a legacy custom set, and is locked for a person who cannot edit", async () => {
		let w = await mountDialog({
			agent: agent({ ability: "custom", ability_label: "Custom" }),
		});
		expect(w.find("[data-extra='routines_enabled']").exists()).toBe(true);
		expect(w.find("[data-extra='apps_enabled']").exists()).toBe(false);
		expect(w.find("[data-extra='files_enabled']").exists()).toBe(false);
		w = await mountDialog({ agent: agent({ can_edit: false, is_owner: false }) });
		expect(
			w.find("[data-extra='files_enabled'] .toggle").attributes("disabled")
		).toBeDefined();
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
		const w = await mountDialog({ agent: computerAgent() });
		expect(w.find("[data-computer-ask]").text()).toContain("Ask before opening the computer");
		expect(askSwitch(w).element.checked).toBe(false);
		await askSwitch(w).setValue(true);
		await save(w).trigger("click");
		await flushPromises();
		expect(api.updateAgent).toHaveBeenCalledWith("UA-1", { computer_ask_first: 1 });
	});

	it("reflects an agent that asks first, and hides when the agent has no computer", async () => {
		let w = await mountDialog({ agent: computerAgent({ computer_ask_first: true }) });
		expect(askSwitch(w).element.checked).toBe(true);
		w = await mountDialog({ agent: computerAgent({ computer: false }) });
		expect(w.find("[data-computer-ask]").exists()).toBe(false);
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
		const w = await mountDialog({ agent: withBot() });
		expect(sec(w).find("h3").text()).toBe("Telegram");
		expect(sec(w).text()).toContain("Let people reach this agent on Telegram");
		expect(sec(w).find("input.fc").exists()).toBe(false);
		expect(sec(w).text()).not.toContain("only read");
		await sw(w).setValue(true);
		const field = sec(w).find("input.fc");
		expect(field.attributes("type")).toBe("password");
		expect(field.attributes("data-label")).toBe("Bot token");
		expect(sec(w).text()).toContain(
			"Create a bot with BotFather in Telegram and paste its token here. It is stored encrypted and never shown again."
		);
		expect(sec(w).text()).toContain(
			"On Telegram this agent can only read. People link their own Telegram from the agent panel."
		);
	});

	it("is the owner's: a shared person has no Telegram section", async () => {
		const w = await mountDialog({
			agent: withBot({ enabled: true }, { is_owner: false, can_edit: false }),
		});
		expect(sec(w).exists()).toBe(false);
		expect(headings(w)).not.toContain("Telegram");
	});

	it("saves the switch and the token in the one update_agent call", async () => {
		api.updateAgent.mockResolvedValue(withBot({ enabled: true, token_set: true }));
		const w = await mountDialog({ agent: withBot() });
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
		const w = await mountDialog({ agent: withBot({ enabled: true, token_set: true }) });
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
		const w = await mountDialog({ agent: withBot({ enabled: false, token_set: true }) });
		await sw(w).setValue(true);
		expect(sec(w).find("[data-token-saved]").exists()).toBe(true);
		await save(w).trigger("click");
		await flushPromises();
		expect(api.updateAgent).toHaveBeenCalledWith("UA-1", { telegram_enabled: 1 });
	});

	it("switching off sends only the switch, even with a half typed token", async () => {
		api.updateAgent.mockResolvedValue(withBot());
		const w = await mountDialog({ agent: withBot({ enabled: true, token_set: false }) });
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
		const w = await mountDialog({ agent: withBot() });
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
		const w = await mountDialog({
			agent: withBot(
				{ enabled: true, token_set: true },
				{ sync: { status: "Failed", error: "user_agent_telegram_unsupported", message } }
			),
		});
		expect(sec(w).find(".err").text()).toBe(message);
		const other = await mountDialog({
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
		const w = await mountDialog({ agent: withBot({ token_set: true }) });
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
