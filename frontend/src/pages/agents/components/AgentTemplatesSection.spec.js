import { describe, it, expect, vi, beforeEach } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";

const fw = vi.hoisted(() => ({
	listTemplates: vi.fn(),
	getTemplate: vi.fn(),
	setTemplateAccess: vi.fn(),
	deleteTemplate: vi.fn(),
	exportTemplate: vi.fn(),
	removeTemplate: vi.fn(),
	searchShareTargets: vi.fn(),
}));
vi.mock("@/api/agentsFramework", () => fw);
const router = vi.hoisted(() => ({ push: vi.fn() }));
vi.mock("vue-router", () => ({ useRouter: () => router }));
const prefill = vi.hoisted(() => ({ setChatPrefill: vi.fn() }));
vi.mock("@/composables/chatPrefill", () => prefill);
vi.mock("frappe-ui", async () => (await import("./frappeUiStubs.js")).stubs);

import { toast } from "./frappeUiStubs.js";
import AgentTemplatesSection from "./AgentTemplatesSection.vue";

const card = (name, extra = {}) => ({
	name,
	template_id: name.toLowerCase(),
	template_name: name,
	summary: `${name} summary`,
	visibility: "Private",
	version: 1,
	mine: true,
	owner: "me@x.io",
	by: "Me",
	may_export: false,
	may_remove: false,
	...extra,
});
const view = (c, extra = {}) => ({
	...c,
	agent: { instructions: "Chase unpaid invoices.", apps: ["gmail"], connector_actions: [] },
	skills: [],
	routines: [],
	questions: [],
	stripped: [],
	residual: "Jarvis checks for names, but cannot catch everything. Read it before you share.",
	...extra,
});
const mountIt = async () => {
	const w = mount(AgentTemplatesSection);
	await flushPromises();
	return w;
};
const names = (w) => w.findAll("[data-template]").map((r) => r.attributes("data-template"));
const menuPick = async (w, name, option) => {
	await w.find(`[data-template='${name}'] .dropdown-trigger`).trigger("click");
	await w.find(`[data-template='${name}'] [data-option='${option}']`).trigger("click");
	await flushPromises();
};
const options = async (w, name) => {
	await w.find(`[data-template='${name}'] .dropdown-trigger`).trigger("click");
	return w.findAll(`[data-template='${name}'] .dropdown-item`).map((o) => o.text());
};

beforeEach(() => {
	for (const f of Object.values(fw)) f.mockReset();
	router.push.mockReset();
	prefill.setChatPrefill.mockReset();
	fw.searchShareTargets.mockResolvedValue([]);
});

describe("AgentTemplatesSection: the list", () => {
	it("says Loading while the first read runs", async () => {
		fw.listTemplates.mockReturnValue(new Promise(() => {}));
		const w = mount(AgentTemplatesSection);
		expect(w.text()).toContain("Loading");
	});

	it("says how to make one when there is none", async () => {
		fw.listTemplates.mockResolvedValue([]);
		const w = await mountIt();
		expect(w.find("[data-templates-empty]").text()).toBe(
			"No templates yet. Open an agent's chat and say: save this agent as a template."
		);
	});

	it("shows the error with Try again, which reads again", async () => {
		fw.listTemplates.mockRejectedValueOnce(new Error("boom"));
		const w = await mountIt();
		expect(w.text()).toContain("Try again");
		fw.listTemplates.mockResolvedValue([card("A")]);
		await w.find("[data-label='Try again']").trigger("click");
		await flushPromises();
		expect(names(w)).toEqual(["A"]);
	});

	it("lists mine first, then the ones shared with me", async () => {
		fw.listTemplates.mockResolvedValue([
			card("Theirs", { mine: false, by: "Priya", visibility: "Shared" }),
			card("Mine"),
		]);
		const w = await mountIt();
		expect(names(w)).toEqual(["Mine", "Theirs"]);
	});

	it("shows name, summary, version, the badge, and by only on the others' rows", async () => {
		fw.listTemplates.mockResolvedValue([
			card("Mine", { version: 3 }),
			card("Shared out", { visibility: "Shared" }),
			card("Theirs", { mine: false, by: "Priya", visibility: "Shared" }),
		]);
		const w = await mountIt();
		const row = (n) => w.find(`[data-template='${n}']`);
		expect(row("Mine").text()).toContain("Mine summary");
		expect(row("Mine").text()).toContain("v3");
		expect(row("Mine").find("[data-visibility]").text()).toBe("Only you");
		expect(row("Shared out").find("[data-visibility]").text()).toBe("Shared");
		expect(row("Mine").find("[data-by]").exists()).toBe(false);
		expect(row("Theirs").find("[data-by]").text()).toBe("by Priya");
	});
});

describe("AgentTemplatesSection: row actions", () => {
	it("an owner gets Use, Share and Delete; a sharee gets Use only", async () => {
		fw.listTemplates.mockResolvedValue([card("Mine"), card("Theirs", { mine: false })]);
		const w = await mountIt();
		expect(await options(w, "Mine")).toEqual(["Use", "Share", "Delete"]);
		expect(await options(w, "Theirs")).toEqual(["Use"]);
	});

	it("Export and Remove show only when the card flags say so", async () => {
		fw.listTemplates.mockResolvedValue([
			card("Theirs", { mine: false, may_export: true, may_remove: true }),
			card("Mine", { may_export: true, may_remove: true }),
		]);
		const w = await mountIt();
		expect(await options(w, "Theirs")).toEqual(["Use", "Export", "Remove"]);
		// the owner has Delete, so no Remove on their own row
		expect(await options(w, "Mine")).toEqual(["Use", "Share", "Export", "Delete"]);
	});

	it("Use hands one sentence to the chat composer, sends nothing and makes nothing", async () => {
		fw.listTemplates.mockResolvedValue([card("Collections")]);
		const w = await mountIt();
		await menuPick(w, "Collections", "Use");
		expect(prefill.setChatPrefill).toHaveBeenCalledTimes(1);
		const payload = prefill.setChatPrefill.mock.calls[0][0];
		expect(payload).toEqual({ text: "Make me an agent from the template Collections." });
		expect(payload.autoSend).toBeUndefined();
		expect(router.push).toHaveBeenCalledWith({ name: "Chat" });
		for (const f of [fw.deleteTemplate, fw.setTemplateAccess, fw.removeTemplate]) {
			expect(f).not.toHaveBeenCalled();
		}
	});

	it("Delete asks first, then removes the row; Cancel keeps it", async () => {
		fw.listTemplates.mockResolvedValue([card("A"), card("B")]);
		fw.deleteTemplate.mockResolvedValue({ name: "A" });
		const w = await mountIt();
		await menuPick(w, "A", "Delete");
		expect(fw.deleteTemplate).not.toHaveBeenCalled();
		expect(w.text()).toContain("Delete A?");
		expect(w.text()).toContain("Agents already made from it stay as they are.");
		await w.find("[data-label='Cancel']").trigger("click");
		await flushPromises();
		expect(names(w)).toEqual(["A", "B"]);
		await menuPick(w, "A", "Delete");
		await w.find("[data-confirm]").trigger("click");
		await flushPromises();
		expect(fw.deleteTemplate).toHaveBeenCalledWith("A");
		expect(names(w)).toEqual(["B"]);
	});

	it("a refused delete brings the row back and toasts the sentence", async () => {
		fw.listTemplates.mockResolvedValue([card("A")]);
		fw.deleteTemplate.mockRejectedValue(new Error("This template was not found."));
		const err = vi.spyOn(toast, "error");
		const w = await mountIt();
		await menuPick(w, "A", "Delete");
		await w.find("[data-confirm]").trigger("click");
		await flushPromises();
		expect(names(w)).toEqual(["A"]);
		expect(err).toHaveBeenCalled();
	});

	it("Remove asks first and calls remove_template", async () => {
		fw.listTemplates.mockResolvedValue([card("T", { mine: false, may_remove: true })]);
		fw.removeTemplate.mockResolvedValue({ name: "T" });
		const w = await mountIt();
		await menuPick(w, "T", "Remove");
		expect(fw.removeTemplate).not.toHaveBeenCalled();
		await w.find("[data-confirm]").trigger("click");
		await flushPromises();
		expect(fw.removeTemplate).toHaveBeenCalledWith("T");
		expect(names(w)).toEqual([]);
	});

	it("a refused export toasts the server's sentence", async () => {
		fw.listTemplates.mockResolvedValue([card("A", { may_export: true })]);
		fw.exportTemplate.mockRejectedValue(
			new Error("Only a System Manager can export a template.")
		);
		const err = vi.spyOn(toast, "error");
		const w = await mountIt();
		await menuPick(w, "A", "Export");
		expect(fw.exportTemplate).toHaveBeenCalledWith("A");
		expect(err).toHaveBeenCalled();
	});
});

describe("AgentTemplatesSection: read view", () => {
	it("shows the questions, routines and what it can do, and the owner's instructions", async () => {
		const c = card("Collections");
		fw.listTemplates.mockResolvedValue([c]);
		fw.getTemplate.mockResolvedValue(
			view(c, {
				questions: [
					{
						key: "q1",
						text: "Which customer group?",
						type: "choice",
						choices: ["A", "B"],
					},
				],
				routines: [
					{
						key: "r1",
						title: "Morning chase",
						trigger: { type: "schedule", cron: "0 9 * * *" },
					},
				],
				agent: {
					instructions: "Chase unpaid invoices.",
					apps: ["gmail"],
					connector_actions: [{ app: "gmail", action: "send" }],
					tools: ["get_doc", "get_list", "propose_routine"],
				},
			})
		);
		const w = await mountIt();
		await w.find("[data-template='Collections'] [data-open]").trigger("click");
		await flushPromises();
		expect(fw.getTemplate).toHaveBeenCalledWith("Collections");
		const q = w.find("[data-question]");
		expect(q.text()).toContain("Which customer group?");
		expect(q.text()).toContain("A, B");
		expect(w.find("[data-routine]").text()).toContain("Morning chase");
		expect(w.find("[data-routine]").text()).toContain("Every day at 9:00 AM");
		const can = w.find("[data-part='can']");
		expect(can.text()).toContain("Uses gmail");
		expect(can.text()).toContain("A custom set of 3 tools");
		expect(can.text()).toContain("gmail: send");
		expect(can.find("[data-can-change]").text()).toContain("Can change or send");
		// no tool id reaches the screen
		expect(can.text()).not.toMatch(/get_doc|get_list|propose_routine|Tool:/);
		expect(w.find("[data-part='instructions']").text()).toContain("Chase unpaid invoices.");
		expect(w.find("[data-residual]").text()).toContain("Read it before you share.");
	});

	it("shows the instructions folded, and no residual line, when it is not the person's own", async () => {
		const c = card("Theirs", { mine: false, by: "Priya" });
		fw.listTemplates.mockResolvedValue([c]);
		fw.getTemplate.mockResolvedValue(view(c));
		const w = await mountIt();
		await w.find("[data-template='Theirs'] [data-open]").trigger("click");
		await flushPromises();
		expect(w.find("[data-template-view]").exists()).toBe(true);
		expect(w.find("[data-part='instructions']").exists()).toBe(true);
		expect(w.find("[data-instructions-text]").exists()).toBe(false);
		await w.find("[data-instructions-toggle]").trigger("click");
		expect(w.find("[data-instructions-text]").text()).toContain("Chase unpaid invoices.");
		await w.find("[data-instructions-toggle]").trigger("click");
		expect(w.find("[data-instructions-text]").exists()).toBe(false);
		expect(w.find("[data-residual]").exists()).toBe(false);
		expect(w.find("[data-share]").exists()).toBe(false);
	});

	it("the owner's instructions are open with no fold; the body scrolls inside the dialog", async () => {
		const c = card("Mine");
		fw.listTemplates.mockResolvedValue([c]);
		fw.getTemplate.mockResolvedValue(view(c));
		const w = await mountIt();
		await w.find("[data-template='Mine'] [data-open]").trigger("click");
		await flushPromises();
		expect(w.find("[data-instructions-toggle]").exists()).toBe(false);
		expect(w.find("[data-instructions-text]").exists()).toBe(true);
		const body = w.find("[data-template-view]");
		expect(body.classes()).toContain("overflow-y-auto");
		expect(body.classes()).toContain("max-h-[60vh]");
	});

	it("shows the apps, the tools by kind and the server's words for when a routine starts", async () => {
		const c = card("Plan");
		fw.listTemplates.mockResolvedValue([c]);
		fw.getTemplate.mockResolvedValue(
			view(c, {
				apps: [{ key: "gmail", label: "Gmail" }],
				tool_groups: {
					read: ["get_list"],
					write: ["send_email"],
					files: [],
					routines: [],
				},
				routines: [
					{
						key: "r1",
						title: "On mail",
						trigger: { type: "app_event", when: "When something new arrives in Gmail" },
					},
				],
			})
		);
		const w = await mountIt();
		await w.find("[data-template='Plan'] [data-open]").trigger("click");
		await flushPromises();
		expect(w.find("[data-part='apps']").text()).toContain("Gmail");
		const tools = w.find("[data-part='tools']");
		expect(tools.text()).toContain("Reads");
		expect(tools.text()).toContain("Changes or sends");
		expect(tools.find("[data-tools-can-change]").text()).toContain("Can change or send");
		expect(tools.text()).not.toContain("Makes files");
		expect(w.find("[data-routine]").text()).toContain("When something new arrives in Gmail");
		expect(w.find("[data-part='can']").exists()).toBe(false);
	});

	it("hides the instructions when the API sends none", async () => {
		const c = card("Mine");
		fw.listTemplates.mockResolvedValue([c]);
		fw.getTemplate.mockResolvedValue(view(c, { agent: { apps: [] } }));
		const w = await mountIt();
		await w.find("[data-template='Mine'] [data-open]").trigger("click");
		await flushPromises();
		expect(w.find("[data-part='instructions']").exists()).toBe(false);
	});

	it("warns before Use when a routine needs a record type the person cannot open", async () => {
		const c = card("Theirs", { mine: false });
		fw.listTemplates.mockResolvedValue([c]);
		fw.getTemplate.mockResolvedValue(
			view(c, {
				warnings: [
					'Routine "Morning chase" works on Sales Invoice records, which you cannot open.',
					'Routine "Fix it" works on Customer records, which you cannot change.',
				],
			})
		);
		const w = await mountIt();
		await w.find("[data-template='Theirs'] [data-open]").trigger("click");
		await flushPromises();
		const part = w.find("[data-part='warnings']");
		expect(part.exists()).toBe(true);
		expect(part.text()).toContain("Before you use it");
		expect(part.findAll("[data-warning]").map((x) => x.text())).toEqual([
			'Routine "Morning chase" works on Sales Invoice records, which you cannot open.',
			'Routine "Fix it" works on Customer records, which you cannot change.',
		]);
		expect(part.find("[data-warnings-badge]").attributes("data-theme")).toBe("orange");
		// a heads-up, not a lock: Use is still there and still hands the sentence over
		expect(w.find("[data-use]").attributes("disabled")).toBeUndefined();
		await w.find("[data-use]").trigger("click");
		expect(prefill.setChatPrefill).toHaveBeenCalled();
	});

	it("shows no warning block when the server sends none, or an older server sends no key", async () => {
		const c = card("Mine");
		fw.listTemplates.mockResolvedValue([c]);
		for (const extra of [{ warnings: [] }, {}]) {
			fw.getTemplate.mockResolvedValue(view(c, extra));
			const w = await mountIt();
			await w.find("[data-template='Mine'] [data-open]").trigger("click");
			await flushPromises();
			expect(w.find("[data-template-view]").exists()).toBe(true);
			expect(w.find("[data-part='warnings']").exists()).toBe(false);
		}
	});

	it("a refused read shows the sentence, and Use from the dialog hands the sentence", async () => {
		const c = card("Theirs", { mine: false });
		fw.listTemplates.mockResolvedValue([c]);
		fw.getTemplate.mockRejectedValue(new Error("This template was not found."));
		const w = await mountIt();
		await w.find("[data-template='Theirs'] [data-open]").trigger("click");
		await flushPromises();
		expect(w.find(".err").exists()).toBe(true);
		await w.find("[data-use]").trigger("click");
		expect(prefill.setChatPrefill).toHaveBeenCalledWith({
			text: "Make me an agent from the template Theirs.",
		});
	});
});

describe("AgentTemplatesSection: share dialog", () => {
	const open = async (w) => {
		await menuPick(w, "Mine", "Share");
	};
	beforeEach(() => {
		fw.searchShareTargets.mockResolvedValue([
			{ type: "User", principal: "ravi@x.io", label: "Ravi" },
			{ type: "Role", principal: "Sales Manager", label: "Sales Manager" },
		]);
	});

	it("saves Shared with the picked people and roles, in the share dialog's shape", async () => {
		const c = card("Mine");
		fw.listTemplates.mockResolvedValue([c]);
		fw.getTemplate.mockResolvedValue(view(c, { access: [] }));
		fw.setTemplateAccess.mockResolvedValue(view({ ...c, visibility: "Shared" }));
		const w = await mountIt();
		await open(w);
		await w.find("[data-pick='User:ravi@x.io']").trigger("click");
		await w.find("[data-pick='Role:Sales Manager']").trigger("click");
		await w.find(".dialog-actions [data-label='Save']").trigger("click");
		await flushPromises();
		expect(fw.setTemplateAccess).toHaveBeenCalledWith("Mine", "Shared", [
			{ type: "User", principal: "ravi@x.io" },
			{ type: "Role", principal: "Sales Manager" },
		]);
		// the row follows the saved visibility
		expect(w.find("[data-template='Mine'] [data-visibility]").text()).toBe("Shared");
	});

	it("says nothing in the picker until the person types, then 'No one matches' when nothing fits", async () => {
		vi.useFakeTimers();
		const c = card("Mine");
		fw.listTemplates.mockResolvedValue([c]);
		fw.getTemplate.mockResolvedValue(view(c, { access: [] }));
		fw.searchShareTargets.mockResolvedValue([]);
		const w = await mountIt();
		await open(w);
		expect(w.text()).not.toContain("No one matches");
		await w.find("input.fc").setValue("zzz");
		await vi.advanceTimersByTimeAsync(300);
		expect(w.text()).toContain("No one matches");
		w.unmount();
		vi.useRealTimers();
	});

	it("does not say 'No one matches' after the last match is picked", async () => {
		const c = card("Mine");
		fw.listTemplates.mockResolvedValue([c]);
		fw.getTemplate.mockResolvedValue(view(c, { access: [] }));
		fw.searchShareTargets.mockResolvedValue([
			{ type: "User", principal: "ravi@x.io", label: "Ravi" },
		]);
		const w = await mountIt();
		await open(w);
		await w.find("[data-pick='User:ravi@x.io']").trigger("click");
		await flushPromises();
		expect(w.text()).not.toContain("No one matches");
	});

	it("starts from the saved list and saves Private when it is emptied", async () => {
		const c = card("Mine", { visibility: "Shared" });
		fw.listTemplates.mockResolvedValue([c]);
		fw.getTemplate.mockResolvedValue(
			view(c, { access: [{ principal_type: "User", principal: "ravi@x.io" }] })
		);
		fw.setTemplateAccess.mockResolvedValue(view({ ...c, visibility: "Private" }));
		const w = await mountIt();
		await open(w);
		expect(w.find("[data-chip='User:ravi@x.io']").exists()).toBe(true);
		await w.find("[data-remove='User:ravi@x.io']").trigger("click");
		await w.find(".dialog-actions [data-label='Save']").trigger("click");
		await flushPromises();
		expect(fw.setTemplateAccess).toHaveBeenCalledWith("Mine", "Private", []);
	});

	it("shows the residual note once someone is added, and the server's refusal as it comes", async () => {
		const c = card("Mine");
		fw.listTemplates.mockResolvedValue([c]);
		fw.getTemplate.mockResolvedValue(view(c, { access: [] }));
		const refusal =
			"Only a Jarvis admin can share a template with everyone on the site. Share it with people or a smaller role.";
		fw.setTemplateAccess.mockRejectedValue(new Error(refusal));
		const w = await mountIt();
		await open(w);
		expect(w.find("[data-residual]").exists()).toBe(false);
		await w.find("[data-pick='Role:Sales Manager']").trigger("click");
		expect(w.find(".dialog [data-residual]").text()).toContain("Read it before you share.");
		await w.find(".dialog-actions [data-label='Save']").trigger("click");
		await flushPromises();
		expect(w.find(".dialog .err").text()).toContain(refusal);
		expect(w.find(".dialog").exists()).toBe(true);
	});
});
