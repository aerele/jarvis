import { describe, it, expect, vi, beforeEach } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";

const api = vi.hoisted(() => ({
	getRoutineStart: vi.fn(),
	setRoutineStart: vi.fn(),
	makeRoutineSecret: vi.fn(),
	listMyApps: vi.fn(),
}));
vi.mock("@/api/agentsFramework", () => api);
vi.mock("@/api", () => ({ searchLink: vi.fn().mockResolvedValue([{ value: "Task" }]) }));
vi.mock("frappe-ui", async () => (await import("./frappeUiStubs.js")).stubs);
import { toast } from "frappe-ui";
import { searchLink } from "@/api";

import RoutineStartDialog from "./RoutineStartDialog.vue";

const start = (kind = "manual", extra = {}) => ({
	name: "r1",
	kind,
	enabled: 0,
	when: "",
	busy: 0,
	schedule: { cron: null, timezone: null, skip_holidays: 0, holiday_list: null, text: "" },
	record_event: { doctype: null, event: null, condition: null },
	state: { doctype: null, condition: null },
	app_event: {},
	webhook: { url: null, header: "X-Jarvis-Secret", has_secret: 0, fields: [] },
	...extra,
});
const routine = { name: "r1", title: "Daily check" };

async function open(data) {
	api.getRoutineStart.mockResolvedValue(data);
	const w = mount(RoutineStartDialog, { props: { modelValue: true, routine } });
	await flushPromises();
	return w;
}
const kindSelect = (w) => w.find("[data-start-kind]");
async function choose(w, value) {
	await kindSelect(w).setValue(value);
	await flushPromises();
}
const save = (w) => w.find("[data-save]");

beforeEach(() => {
	Object.values(api).forEach((f) => f.mockReset());
	api.listMyApps.mockResolvedValue({ apps: [{ key: "gmail", label: "Gmail" }] });
	vi.spyOn(toast, "success").mockImplementation(() => {});
});

describe("RoutineStartDialog", () => {
	it("is titled for the routine and lists six plain choices", async () => {
		const w = await open(start());
		expect(w.text()).toContain("How Daily check starts");
		const labels = kindSelect(w)
			.findAll("option")
			.map((o) => o.text());
		expect(labels).toEqual([
			"When I run it",
			"On a schedule",
			"When a record changes",
			"When a record reaches a state",
			"When a connected app sends something",
			"When a web address is called",
		]);
	});

	it("shows only the fields of the chosen kind", async () => {
		const w = await open(start());
		expect(w.find("[data-start-doctype]").exists()).toBe(false);
		await choose(w, "document_event");
		expect(w.find("[data-start-doctype]").exists()).toBe(true);
		expect(w.find("[data-start-event]").exists()).toBe(true);
		await choose(w, "state_reached");
		expect(w.find("[data-start-doctype]").exists()).toBe(true);
		expect(w.find("[data-start-event]").exists()).toBe(false);
		await choose(w, "app_event");
		// an app, but none watched yet: no empty Select, the one line says to ask Jarvis
		expect(w.find("[data-start-app]").exists()).toBe(false);
		expect(w.find("[data-start-no-apps]").exists()).toBe(false);
		expect(w.text()).toContain("Ask Jarvis to choose what to watch.");
		expect(w.find("[data-start-doctype]").exists()).toBe(false);
		await choose(w, "webhook");
		expect(w.text()).toContain("Save first. Then you can make a secret.");
		await choose(w, "schedule");
		expect(w.text()).toContain("Ask Jarvis to change the schedule.");
	});

	it("saves a record change with the server's event name", async () => {
		const w = await open(start());
		api.setRoutineStart.mockResolvedValue(start("document_event"));
		await choose(w, "document_event");
		expect(save(w).attributes("disabled")).toBeDefined();
		await w.find("[data-start-doctype] .opt").trigger("click");
		await w.find("[data-start-event]").setValue("on_submit");
		await save(w).trigger("click");
		await flushPromises();
		expect(api.setRoutineStart).toHaveBeenCalledWith("r1", "document_event", {
			doctype: "Task",
			event: "on_submit",
		});
		expect(toast.success).toHaveBeenCalledWith(
			"Saved. It is switched off. Test it, then switch it on."
		);
		// one call only: a second copy in the page is the toast library's hidden screen-reader line
		expect(toast.success).toHaveBeenCalledTimes(1);
		expect(w.emitted("saved")).toHaveLength(1);
	});

	it("keeps the stored condition of a record change it cannot edit", async () => {
		const cond = { status: "Overdue" };
		const w = await open(
			start("document_event", {
				record_event: { doctype: "Task", event: "after_insert", condition: cond },
			})
		);
		expect(w.find("[data-start-condition]").text()).toContain("status is Overdue");
		await w.find("[data-start-event]").setValue("on_update");
		api.setRoutineStart.mockResolvedValue(start("document_event"));
		await save(w).trigger("click");
		await flushPromises();
		expect(api.setRoutineStart).toHaveBeenCalledWith("r1", "document_event", {
			doctype: "Task",
			event: "on_update",
			condition: cond,
		});
	});

	it("saves a state routine with its stored condition and a new record type", async () => {
		const cond = { status: "Overdue" };
		const w = await open(
			start("state_reached", { state: { doctype: "Invoice", condition: cond } })
		);
		await w.find("[data-start-doctype] .opt").trigger("click");
		api.setRoutineStart.mockResolvedValue(start("state_reached"));
		await save(w).trigger("click");
		await flushPromises();
		expect(api.setRoutineStart).toHaveBeenCalledWith("r1", "state_reached", {
			doctype: "Task",
			condition: cond,
		});
	});

	it("a state start with no stored condition cannot be saved here", async () => {
		const w = await open(start());
		await choose(w, "state_reached");
		expect(w.text()).toContain("Ask Jarvis to set the condition.");
		expect(save(w).attributes("disabled")).toBeDefined();
	});

	it("saves a connected app with the chosen app and the stored rest", async () => {
		const ev = { app: "outlook", action: "list_mail", since_arg: "since", id: "id" };
		const w = await open(start("app_event", { app: undefined, app_event: ev }));
		await w.find("[data-start-app]").setValue("gmail");
		api.setRoutineStart.mockResolvedValue(start("app_event"));
		await save(w).trigger("click");
		await flushPromises();
		expect(api.setRoutineStart).toHaveBeenCalledWith("r1", "app_event", {
			...ev,
			app: "gmail",
		});
	});

	it("saves manual and webhook with their own settings", async () => {
		const w = await open(
			start("document_event", { record_event: { doctype: "Task", event: "on_update" } })
		);
		api.setRoutineStart.mockResolvedValue(start("manual"));
		await choose(w, "manual");
		await save(w).trigger("click");
		await flushPromises();
		expect(api.setRoutineStart).toHaveBeenLastCalledWith("r1", "manual", {});
		await choose(w, "webhook");
		api.setRoutineStart.mockResolvedValue(start("webhook"));
		await save(w).trigger("click");
		await flushPromises();
		expect(api.setRoutineStart).toHaveBeenLastCalledWith("r1", "webhook", { fields: [] });
	});

	it("shows the server's sentence when a save is refused", async () => {
		const w = await open(start("webhook"));
		await choose(w, "manual");
		api.setRoutineStart.mockRejectedValue({ message: "You need read access to Task." });
		await save(w).trigger("click");
		await flushPromises();
		expect(w.text()).toContain("You need read access to Task.");
	});

	it("disables Save while a run is in progress", async () => {
		const w = await open(start("webhook", { busy: 1 }));
		await choose(w, "manual");
		expect(w.text()).toContain("A run is in progress.");
		expect(save(w).attributes("disabled")).toBeDefined();
	});

	it("shows the secret once, with Copy, and not again after close and reopen", async () => {
		api.makeRoutineSecret.mockResolvedValue({
			url: "https://x.test/hook/abc",
			header: "X-Jarvis-Secret",
			secret: "s3cr3t-value",
		});
		const w = await open(start("webhook"));
		await w.find("[data-make-secret]").trigger("click");
		await flushPromises();
		expect(w.find("[data-start-secret]").text()).toContain("s3cr3t-value");
		expect(w.text()).toContain("Copy it now. It is not shown again.");
		expect(w.text()).toContain("https://x.test/hook/abc");
		await w.setProps({ modelValue: false });
		api.getRoutineStart.mockResolvedValue(
			start("webhook", {
				webhook: {
					url: "https://x.test/hook/abc",
					header: "X-Jarvis-Secret",
					has_secret: 1,
					fields: [],
				},
			})
		);
		await w.setProps({ modelValue: true });
		await flushPromises();
		expect(w.text()).not.toContain("s3cr3t-value");
		expect(w.text()).toContain("https://x.test/hook/abc");
		expect(w.find("[data-copy-address]").exists()).toBe(true);
	});

	it("asks before it makes a new secret", async () => {
		api.makeRoutineSecret.mockResolvedValue({ url: "u", header: "h", secret: "new" });
		const w = await open(
			start("webhook", {
				webhook: {
					url: "https://x.test/h",
					header: "X-Jarvis-Secret",
					has_secret: 1,
					fields: ["a", "b"],
				},
			})
		);
		expect(w.text()).toContain("Reads: a, b");
		await w.find("[data-make-secret]").trigger("click");
		expect(api.makeRoutineSecret).not.toHaveBeenCalled();
		expect(w.text()).toContain("The old secret stops working at once.");
		await w.find("[data-confirm-secret]").trigger("click");
		await flushPromises();
		expect(api.makeRoutineSecret).toHaveBeenCalledWith("r1");
		expect(w.find("[data-start-secret]").text()).toContain("new");
	});
});

describe("RoutineStartDialog: kept values, apps and the record search", () => {
	it("keeps the record type of a kind while the dialog is open", async () => {
		const w = await open(start("manual"));
		await choose(w, "document_event");
		await w.find("[data-start-doctype] .opt").trigger("click");
		await choose(w, "manual");
		await choose(w, "document_event");
		expect(save(w).attributes("disabled")).toBeUndefined();
		// the other record kind starts from the record type already picked
		await choose(w, "state_reached");
		expect(w.find("[data-start-doctype]").exists()).toBe(true);
		const ac = w.findComponent("[data-start-doctype]");
		expect(ac.props("modelValue")).toBe("Task");
	});

	it("with no connected app it shows one line, not an empty Select", async () => {
		api.listMyApps.mockResolvedValue({ apps: [] });
		const w = await open(start("manual"));
		await choose(w, "app_event");
		expect(w.find("[data-start-app]").exists()).toBe(false);
		expect(w.find("[data-start-no-apps]").text()).toBe("Connect an app first.");
		// the one line is a button to Settings > Connectors, and the "Ask Jarvis" line stays away
		expect(w.find("[data-start-no-apps] button").exists()).toBe(true);
		expect(w.text()).not.toContain("Ask Jarvis to choose what to watch.");
	});

	it("a typed query reaches the search, asking for 20 rows", async () => {
		vi.useFakeTimers();
		try {
			const w = await open(start("document_event"));
			searchLink.mockClear();
			// the field is the input of a Combobox (not an Autocomplete whose search box sits in
			// a popover outside the Dialog's focus trap): type into that input
			const input = w.find("[data-start-doctype] input");
			expect(input.exists()).toBe(true);
			await input.setValue("ToD");
			await vi.advanceTimersByTimeAsync(400);
			expect(searchLink).toHaveBeenCalledWith("DocType", "ToD", 20);
		} finally {
			vi.useRealTimers();
		}
	});
});
