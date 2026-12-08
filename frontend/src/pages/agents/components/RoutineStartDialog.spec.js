import { describe, it, expect, vi, beforeEach } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";

const api = vi.hoisted(() => ({
	getRoutineStart: vi.fn(),
	setRoutineStart: vi.fn(),
	makeRoutineSecret: vi.fn(),
	getStartFields: vi.fn(),
	getStartApps: vi.fn(),
	checkRoutineWatch: vi.fn().mockResolvedValue({ watch: null }),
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
	schedule: {
		cron: null,
		timezone: null,
		skip_holidays: 0,
		holiday_list: null,
		text: "",
		simple: null,
		site_timezone: "Asia/Kolkata",
	},
	record_event: { doctype: null, event: null, condition: null, filter: null },
	state: { doctype: null, condition: null, filter: null },
	app_event: {},
	webhook: { url: null, header: "X-Jarvis-Secret", has_secret: 0, fields: [] },
	...extra,
});
const routine = { name: "r1", title: "Daily check" };

const op = (o, label, value, kinds, starts = ["document_event", "state_reached"]) => ({
	op: o,
	label,
	value,
	kinds,
	starts,
});
const ALL = ["text", "number", "date", "check", "choice", "link"];
export const FIELDS = {
	doctype: "Task",
	label: "Task",
	submittable: false,
	max_rows: 5,
	max_list_values: 20,
	max_text: 140,
	fields: [
		{
			fieldname: "status",
			label: "Status",
			kind: "choice",
			options: [
				{ value: "Open", label: "Open" },
				{ value: "Overdue", label: "Overdue" },
			],
		},
		{ fieldname: "subject", label: "Subject", kind: "text" },
		{ fieldname: "total", label: "Total", kind: "number" },
		{ fieldname: "due", label: "Due date", kind: "date" },
		{ fieldname: "done", label: "Done", kind: "check" },
		{ fieldname: "owner", label: "Owner", kind: "link", link_doctype: "User" },
	],
	operators: [
		op("is", "is", "one", ALL),
		op("is_not", "is not", "one", ["text", "number", "date", "choice", "link"]),
		op("is_one_of", "is one of", "list", ["text", "choice", "link"]),
		op("greater_than", "is more than", "one", ["number", "date"]),
		op("is_set", "is set", "none", ["text", "number", "date", "choice", "link"]),
		op("changed", "changed", "none", ALL, ["document_event"]),
	],
};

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
// The Field control is a Combobox: the option is pressed by its label.
async function pickField(w, fieldname, at = 0) {
	const label = FIELDS.fields.find((f) => f.fieldname === fieldname).label;
	const box = w.findAll("[data-row-field]")[at];
	await box
		.findAll(".opt")
		.find((o) => o.text() === label)
		.trigger("click");
	await flushPromises();
}

beforeEach(() => {
	Object.values(api).forEach((f) => f.mockReset());
	api.getStartFields.mockResolvedValue(FIELDS);
	api.getStartApps.mockResolvedValue({ apps: [], every_minutes: 5, max_on_per_person: 3 });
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

	it("shows only the controls of the chosen kind", async () => {
		api.getStartApps.mockResolvedValue({
			apps: [{ key: "gmail", label: "Gmail", actions: [] }],
			every_minutes: 5,
		});
		const w = await open(start());
		expect(w.find("[data-start-doctype]").exists()).toBe(false);
		await choose(w, "document_event");
		expect(w.find("[data-start-doctype]").exists()).toBe(true);
		expect(w.find("[data-start-event]").exists()).toBe(true);
		await choose(w, "state_reached");
		expect(w.find("[data-start-doctype]").exists()).toBe(true);
		expect(w.find("[data-start-event]").exists()).toBe(false);
		await choose(w, "app_event");
		expect(w.find("[data-start-app]").exists()).toBe(true);
		expect(w.find("[data-start-doctype]").exists()).toBe(false);
		await choose(w, "webhook");
		expect(w.text()).toContain("Save first. Then you can make a secret.");
		await choose(w, "schedule");
		expect(w.find("[data-sched-repeat]").exists()).toBe(true);
		expect(w.text()).not.toContain("Ask Jarvis");
	});

	it("saves a record change with the server's event name and no rows", async () => {
		api.getStartFields.mockResolvedValue({ ...FIELDS, submittable: true });
		const w = await open(start());
		api.setRoutineStart.mockResolvedValue(start("document_event"));
		await choose(w, "document_event");
		expect(save(w).attributes("disabled")).toBeDefined();
		await w.find("[data-start-doctype] .opt").trigger("click");
		await flushPromises();
		expect(api.getStartFields).toHaveBeenCalledWith("r1", "Task");
		await w.find("[data-start-event]").setValue("on_submit");
		await save(w).trigger("click");
		await flushPromises();
		expect(api.setRoutineStart).toHaveBeenCalledWith("r1", "document_event", {
			doctype: "Task",
			event: "on_submit",
			rows: [],
		});
		expect(toast.success).toHaveBeenCalledWith(
			"Saved. It is switched off. Test it, then switch it on."
		);
		// one call only: a second copy in the page is the toast library's hidden screen-reader line
		expect(toast.success).toHaveBeenCalledTimes(1);
		expect(w.emitted("saved")).toHaveLength(1);
	});

	it("selects the record type text on focus so typing replaces it", async () => {
		const w = await open(start("document_event"));
		const root = w.find("[data-start-doctype]");
		root.element.select = vi.fn();
		await root.trigger("focus");
		expect(root.element.select).toHaveBeenCalled();
	});

	it("shows a stored condition read-only and keeps it: no rows are sent", async () => {
		const w = await open(
			start("document_event", {
				record_event: {
					doctype: "Task",
					event: "after_insert",
					condition: { a: 1 },
					filter: { custom: true, text: "Status is Overdue or Open" },
				},
			})
		);
		const box = w.find("[data-start-custom]");
		expect(box.text()).toContain("Status is Overdue or Open");
		expect(box.text()).toContain("This condition was set another way. Saving here keeps it.");
		expect(w.find("[data-start-row]").exists()).toBe(false);
		expect(save(w).attributes("disabled")).toBeDefined();
		await w.find("[data-start-event]").setValue("on_update");
		api.setRoutineStart.mockResolvedValue(start("document_event"));
		await save(w).trigger("click");
		await flushPromises();
		expect(api.setRoutineStart).toHaveBeenCalledWith("r1", "document_event", {
			doctype: "Task",
			event: "on_update",
		});
	});

	it("a condition set another way can be replaced by new rows", async () => {
		const w = await open(
			start("state_reached", {
				state: {
					doctype: "Task",
					condition: {},
					filter: { custom: true, text: "Odd condition" },
				},
			})
		);
		await w.find("[data-replace-condition]").trigger("click");
		expect(w.find("[data-start-custom]").exists()).toBe(false);
		expect(w.text()).toContain("Add at least one condition.");
	});

	it("a refused save that kept the condition says to set a new one; the words go on any change", async () => {
		api.getStartFields.mockResolvedValue({ ...FIELDS, submittable: true });
		const w = await open(
			start("document_event", {
				record_event: {
					doctype: "Task",
					event: "after_insert",
					condition: {},
					filter: { custom: true, text: "Odd condition" },
				},
			})
		);
		await w.find("[data-start-event]").setValue("on_update");
		api.setRoutineStart.mockRejectedValue(new Error("The condition cannot be used."));
		await save(w).trigger("click");
		await flushPromises();
		expect(w.text()).toContain("The condition cannot be used.");
		expect(w.find("[data-start-kept]").text()).toBe("Set a new condition to go on.");
		await w.find("[data-replace-condition]").trigger("click");
		await flushPromises();
		expect(w.text()).not.toContain("The condition cannot be used.");
		expect(w.find("[data-start-kept]").exists()).toBe(false);
	});

	it("offers Submitted and Cancelled only for a record type that can be submitted", async () => {
		const w = await open(
			start("document_event", {
				record_event: {
					doctype: "Task",
					event: "after_insert",
					condition: null,
					filter: null,
				},
			})
		);
		const events = () =>
			w
				.find("[data-start-event]")
				.findAll("option")
				.map((o) => o.text());
		expect(events()).toEqual(["Created", "Saved"]);
		const kept = await open(
			start("document_event", {
				record_event: {
					doctype: "Task",
					event: "on_submit",
					condition: null,
					filter: null,
				},
			})
		);
		expect(
			kept
				.find("[data-start-event]")
				.findAll("option")
				.map((o) => o.text())
		).toEqual(["Created", "Saved", "Submitted"]);
		api.getStartFields.mockResolvedValue({ ...FIELDS, submittable: true });
		const can = await open(
			start("document_event", {
				record_event: {
					doctype: "Task",
					event: "after_insert",
					condition: null,
					filter: null,
				},
			})
		);
		expect(can.find("[data-start-event]").findAll("option")).toHaveLength(4);
	});

	it("a state routine says how often Jarvis checks, from the server's number", async () => {
		const w = await open(
			start("state_reached", {
				state: {
					doctype: "Task",
					condition: {},
					filter: { custom: false, rows: [], text: "" },
					every_minutes: 15,
				},
			})
		);
		expect(w.find("[data-state-every]").text()).toContain("Jarvis checks every 15 minutes.");
	});
});

describe("RoutineStartDialog: condition rows", () => {
	const stateStart = (rows) =>
		start("state_reached", {
			state: { doctype: "Task", condition: {}, filter: { custom: false, rows, text: "" } },
		});

	it("fills the rows from the stored condition and says all must hold for two", async () => {
		const w = await open(
			stateStart([
				{ field: "status", op: "is", value: "Overdue" },
				{ field: "total", op: "greater_than", value: 100 },
			])
		);
		const rows = w.findAll("[data-start-row]");
		expect(rows).toHaveLength(2);
		expect(rows[0].find("[data-row-field] input").element.value).toBe("status");
		expect(rows[0].find("[data-row-one]").element.value).toBe("Overdue");
		expect(rows[1].find("[data-row-op]").element.value).toBe("greater_than");
		expect(rows[1].find("[data-row-one]").element.value).toBe("100");
		expect(w.text()).toContain("All of these must be true.");
		// nothing changed: Save is shut
		expect(save(w).attributes("disabled")).toBeDefined();
	});

	it("says nothing about 'all' for one row and sends typed values on Save", async () => {
		const w = await open(stateStart([{ field: "total", op: "greater_than", value: 100 }]));
		expect(w.text()).not.toContain("All of these must be true.");
		await w.find("[data-row-one]").setValue("250");
		api.setRoutineStart.mockResolvedValue(stateStart([]));
		await save(w).trigger("click");
		await flushPromises();
		expect(api.setRoutineStart).toHaveBeenCalledWith("r1", "state_reached", {
			doctype: "Task",
			rows: [{ field: "total", op: "greater_than", value: 250 }],
		});
	});

	it("a state start needs a condition; an empty row blocks Save", async () => {
		const w = await open(start());
		await choose(w, "state_reached");
		await w.find("[data-start-doctype] .opt").trigger("click");
		await flushPromises();
		expect(w.text()).toContain("Add at least one condition.");
		expect(save(w).attributes("disabled")).toBeDefined();
		await w.find("[data-add-row]").trigger("click");
		expect(w.text()).toContain("Fill in every condition.");
		expect(save(w).attributes("disabled")).toBeDefined();
		await w.find("[data-row-one]").setValue("Overdue");
		expect(save(w).attributes("disabled")).toBeUndefined();
		api.setRoutineStart.mockResolvedValue(stateStart([]));
		await save(w).trigger("click");
		await flushPromises();
		expect(api.setRoutineStart).toHaveBeenCalledWith("r1", "state_reached", {
			doctype: "Task",
			rows: [{ field: "status", op: "is", value: "Overdue" }],
		});
	});

	it("the test choices follow the field's kind and the start kind", async () => {
		const w = await open(start());
		await choose(w, "document_event");
		await w.find("[data-start-doctype] .opt").trigger("click");
		await flushPromises();
		await w.find("[data-add-row]").trigger("click");
		const labels = () =>
			w
				.find("[data-row-op]")
				.findAll("option")
				.map((o) => o.text());
		expect(labels()).toEqual(["is", "is not", "is one of", "is set", "changed"]);
		await pickField(w, "done");
		expect(labels()).toEqual(["is", "changed"]);
		await pickField(w, "total");
		expect(labels()).toEqual(["is", "is not", "is more than", "is set", "changed"]);
		// "changed" is offered only on a record change
		await choose(w, "state_reached");
		await w.find("[data-start-doctype] .opt").trigger("click");
		await flushPromises();
		await w.find("[data-add-row]").trigger("click");
		await pickField(w, "subject");
		expect(labels()).toEqual(["is", "is not", "is one of", "is set"]);
	});

	it("a test without a value shows no value control and sends no value", async () => {
		const w = await open(start());
		await choose(w, "document_event");
		await w.find("[data-start-doctype] .opt").trigger("click");
		await flushPromises();
		await w.find("[data-add-row]").trigger("click");
		await pickField(w, "subject");
		await w.find("[data-row-op]").setValue("is_set");
		expect(w.find("[data-row-value]").exists()).toBe(false);
		api.setRoutineStart.mockResolvedValue(start("document_event"));
		await save(w).trigger("click");
		await flushPromises();
		expect(api.setRoutineStart).toHaveBeenCalledWith("r1", "document_event", {
			doctype: "Task",
			event: "after_insert",
			rows: [{ field: "subject", op: "is_set" }],
		});
	});

	it("a list of values: commas for text, ticks for a choice", async () => {
		const w = await open(start());
		await choose(w, "document_event");
		await w.find("[data-start-doctype] .opt").trigger("click");
		await flushPromises();
		await w.find("[data-add-row]").trigger("click");
		await pickField(w, "subject");
		await w.find("[data-row-op]").setValue("is_one_of");
		await w.find("[data-row-list]").setValue("a, b ,, c");
		api.setRoutineStart.mockResolvedValue(
			start("document_event", {
				record_event: {
					doctype: "Task",
					event: "after_insert",
					condition: null,
					filter: null,
				},
			})
		);
		await save(w).trigger("click");
		await flushPromises();
		expect(api.setRoutineStart.mock.calls.at(-1)[2].rows).toEqual([
			{ field: "subject", op: "is_one_of", value: ["a", "b", "c"] },
		]);
		await w.find("[data-add-row]").trigger("click");
		await pickField(w, "status");
		await w.find("[data-row-op]").setValue("is_one_of");
		expect(save(w).attributes("disabled")).toBeDefined();
		await w.findAll("[data-row-choices] .check")[1].setValue(true);
		await save(w).trigger("click");
		await flushPromises();
		expect(api.setRoutineStart.mock.calls.at(-1)[2].rows).toEqual([
			{ field: "status", op: "is_one_of", value: ["Overdue"] },
		]);
	});

	it("a row can be removed, and a number must be a number", async () => {
		const w = await open(stateStart([{ field: "total", op: "greater_than", value: 100 }]));
		await w.find("[data-row-one]").setValue("abc");
		expect(save(w).attributes("disabled")).toBeDefined();
		await w.find("[data-remove-row]").trigger("click");
		expect(w.findAll("[data-start-row]")).toHaveLength(0);
		expect(w.text()).toContain("Add at least one condition.");
	});

	it("shows the server's sentence when the fields cannot be read", async () => {
		api.getStartFields.mockRejectedValue({
			message: "You cannot start a routine from that kind of record.",
		});
		const w = await open(start("document_event"));
		await w.find("[data-start-doctype] .opt").trigger("click");
		await flushPromises();
		expect(w.text()).toContain("You cannot start a routine from that kind of record.");
		expect(save(w).attributes("disabled")).toBeDefined();
	});
});

describe("RoutineStartDialog: schedule", () => {
	const sched = (simple, extra = {}) =>
		start("schedule", {
			schedule: {
				cron: "30 8 * * *",
				timezone: null,
				skip_holidays: 0,
				holiday_list: null,
				text: "Every day at 8:30 AM",
				simple,
				site_timezone: "Asia/Kolkata",
				...extra,
			},
		});
	const daily = { custom: false, repeat: "daily", time: "08:30", days: [], day_of_month: null };

	it("fills Repeat and Time from the stored schedule and shows the zone as text", async () => {
		const w = await open(sched(daily));
		expect(w.find("[data-sched-repeat]").element.value).toBe("daily");
		expect(w.find("[data-sched-time]").element.value).toBe("08:30");
		expect(w.find("[data-sched-zone]").text()).toBe("Time zone: Asia/Kolkata");
		expect(w.find("[data-schedule-custom]").exists()).toBe(false);
		expect(save(w).attributes("disabled")).toBeDefined();
		expect(w.text()).not.toContain("Ask Jarvis");
	});

	it("sends Repeat, Time and the chosen days", async () => {
		const w = await open(sched(daily));
		await w.find("[data-sched-repeat]").setValue("weekly");
		expect(save(w).attributes("disabled")).toBeDefined();
		expect(w.text()).toContain("Pick at least one day.");
		const boxes = w.findAll("[data-sched-days] .check");
		expect(boxes).toHaveLength(7);
		await boxes[2].setValue(true);
		await boxes[0].setValue(true);
		await w.find("[data-sched-time]").setValue("07:00");
		api.setRoutineStart.mockResolvedValue(sched(daily));
		await save(w).trigger("click");
		await flushPromises();
		expect(api.setRoutineStart).toHaveBeenCalledWith("r1", "schedule", {
			skip_holidays: 0,
			repeat: "weekly",
			time: "07:00",
			days: ["Monday", "Wednesday"],
		});
	});

	it("monthly takes a day number from 1 to 31", async () => {
		const w = await open(sched(daily));
		await w.find("[data-sched-repeat]").setValue("monthly");
		await w.find("[data-sched-dom]").setValue("40");
		expect(save(w).attributes("disabled")).toBeDefined();
		await w.find("[data-sched-dom]").setValue("31");
		expect(w.find("[data-sched-dom-note]").text()).toBe("Months with fewer days are skipped.");
		await w.find("[data-sched-dom]").setValue("15");
		expect(w.find("[data-sched-dom-note]").exists()).toBe(false);
		api.setRoutineStart.mockResolvedValue(sched(daily));
		await save(w).trigger("click");
		await flushPromises();
		expect(api.setRoutineStart).toHaveBeenCalledWith("r1", "schedule", {
			skip_holidays: 0,
			repeat: "monthly",
			time: "08:30",
			day_of_month: 15,
		});
	});

	it("skip holidays shows the list picker and sends both keys", async () => {
		const w = await open(sched(daily));
		expect(w.find("[data-sched-holiday]").exists()).toBe(false);
		await w.find("[data-sched-skip] .check").setValue(true);
		expect(w.find("[data-sched-holiday]").exists()).toBe(true);
		await w.find("[data-sched-holiday] .opt").trigger("click");
		await flushPromises();
		expect(searchLink).toHaveBeenCalledWith("Holiday List", expect.anything(), 20);
		api.setRoutineStart.mockResolvedValue(sched(daily));
		await save(w).trigger("click");
		await flushPromises();
		expect(api.setRoutineStart).toHaveBeenCalledWith("r1", "schedule", {
			skip_holidays: 1,
			holiday_list: "Task",
			repeat: "daily",
			time: "08:30",
		});
	});

	it("a schedule set another way is shown and kept: no when-keys until changed", async () => {
		const w = await open(
			sched(
				{ custom: true, text: "Every 30 minutes" },
				{ cron: "*/30 * * * *", text: "Every 30 minutes" }
			)
		);
		const box = w.find("[data-schedule-custom]");
		expect(box.text()).toContain("Every 30 minutes");
		expect(box.text()).toContain(
			"This schedule was set another way. Pick a new one to change it."
		);
		expect(save(w).attributes("disabled")).toBeDefined();
		// only the holiday choice changes: the stored schedule is kept
		await w.find("[data-sched-skip] .check").setValue(true);
		expect(save(w).attributes("disabled")).toBeDefined();
		expect(w.text()).toContain("Pick a holiday list.");
		await w.find("[data-sched-holiday] .opt").trigger("click");
		api.setRoutineStart.mockResolvedValue(sched(daily));
		await save(w).trigger("click");
		await flushPromises();
		expect(api.setRoutineStart).toHaveBeenLastCalledWith("r1", "schedule", {
			skip_holidays: 1,
			holiday_list: "Task",
		});
		// a new Repeat replaces it
		await w.find("[data-sched-repeat]").setValue("weekdays");
		await save(w).trigger("click");
		await flushPromises();
		expect(api.setRoutineStart.mock.calls.at(-1)[2]).toMatchObject({
			repeat: "weekdays",
			time: "08:30",
		});
	});

	it("a new schedule from another kind starts at every day, 09:00", async () => {
		const w = await open(start());
		await choose(w, "schedule");
		expect(w.find("[data-sched-repeat]").element.value).toBe("daily");
		api.setRoutineStart.mockResolvedValue(sched(daily));
		await save(w).trigger("click");
		await flushPromises();
		expect(api.setRoutineStart).toHaveBeenCalledWith("r1", "schedule", {
			skip_holidays: 0,
			repeat: "daily",
			time: "09:00",
		});
	});
});

describe("RoutineStartDialog: app event", () => {
	const APPS = {
		apps: [
			{
				key: "gmail",
				label: "Gmail",
				actions: [
					{
						id: "list_mail",
						label: "New mail",
						description: "Mail that arrives in a folder.",
						args: [
							{
								name: "folder",
								label: "Folder",
								kind: "text",
								required: true,
								help: "Like Inbox.",
							},
							{
								name: "limit",
								label: "How many",
								kind: "number",
								required: false,
								help: "",
							},
						],
					},
					{ id: "list_labels", label: "Labels", description: "", args: [] },
				],
			},
			{ key: "outlook", label: "Outlook", actions: [] },
		],
		every_minutes: 5,
		max_on_per_person: 3,
	};
	const stored = {
		app: "gmail",
		action: "list_mail",
		args: { folder: "Inbox" },
		since_arg: "since",
		id: "id",
	};
	const appStart = (ev = stored) => start("app_event", { app_event: ev });
	beforeEach(() => api.getStartApps.mockResolvedValue(APPS));

	it("fills App, What to watch and the arguments from the stored event", async () => {
		const w = await open(appStart());
		expect(w.find("[data-start-app]").element.value).toBe("gmail");
		expect(w.find("[data-start-action]").element.value).toBe("list_mail");
		expect(w.text()).toContain("Mail that arrives in a folder.");
		expect(w.text()).toContain("Like Inbox.");
		expect(w.text()).toContain("Jarvis checks every 5 minutes.");
		const args = w.findAll("[data-start-arg]");
		expect(args).toHaveLength(2);
		expect(args[0].find("input").element.value).toBe("Inbox");
		expect(save(w).attributes("disabled")).toBeDefined();
	});

	it("a required argument blocks Save; Save sends app, action and args", async () => {
		const w = await open(appStart());
		const folder = w.findAll("[data-start-arg]")[0].find("input");
		await folder.setValue("");
		expect(save(w).attributes("disabled")).toBeDefined();
		expect(w.text()).toContain("Fill in the starred items.");
		await folder.setValue("Work");
		await w.findAll("[data-start-arg]")[1].find("input").setValue("5");
		api.setRoutineStart.mockResolvedValue(appStart());
		await save(w).trigger("click");
		await flushPromises();
		// the same action keeps the stored advanced keys
		expect(api.setRoutineStart).toHaveBeenCalledWith("r1", "app_event", {
			since_arg: "since",
			id: "id",
			app: "gmail",
			action: "list_mail",
			args: { folder: "Work", limit: 5 },
		});
	});

	it("another action drops the stored advanced keys", async () => {
		const w = await open(appStart());
		await w.find("[data-start-action]").setValue("list_labels");
		api.setRoutineStart.mockResolvedValue(appStart());
		await save(w).trigger("click");
		await flushPromises();
		expect(api.setRoutineStart).toHaveBeenCalledWith("r1", "app_event", {
			app: "gmail",
			action: "list_labels",
			args: {},
		});
	});

	it("an action that is gone says so and cannot be saved", async () => {
		const w = await open(appStart({ app: "gmail", action: "old_action", args: {} }));
		expect(w.text()).toContain("No longer available. Pick another.");
		expect(save(w).attributes("disabled")).toBeDefined();
	});

	it("with no connected app it shows one line, not an empty Select", async () => {
		api.getStartApps.mockResolvedValue({ apps: [], every_minutes: 5 });
		const w = await open(start());
		await choose(w, "app_event");
		expect(w.find("[data-start-app]").exists()).toBe(false);
		expect(w.find("[data-start-no-apps]").text()).toBe("Connect an app first.");
		expect(w.find("[data-start-no-apps] button").exists()).toBe(true);
		expect(w.text()).not.toContain("Ask Jarvis");
	});
});

describe("RoutineStartDialog: the rest", () => {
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
		await flushPromises();
		expect(save(w).attributes("disabled")).toBeUndefined();
		// the other record kind starts from the record type already picked
		await choose(w, "state_reached");
		expect(w.find("[data-start-doctype]").exists()).toBe(true);
		const ac = w.findComponent("[data-start-doctype]");
		expect(ac.props("modelValue")).toBe("Task");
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
