import { describe, expect, it } from "vitest";
import {
	alwaysAsks,
	answersOf,
	askPlace,
	dayOf,
	dayValue,
	filterLine,
	filtersFromRows,
	fromServer,
	giveAnswer,
	insertStep,
	keysOf,
	linesOf,
	mayStand,
	missingFilters,
	newStep,
	orderChoices,
	removeStep,
	rootOf,
	rowsFromFilters,
	shortList,
	sourcesFor,
	toServer,
	whenLine,
} from "./routineBuilder";

const FIELDS = {
	fields: [
		{ fieldname: "status", label: "Status", kind: "choice", options: [{ value: "Overdue" }] },
		{ fieldname: "due_date", label: "Due Date", kind: "date" },
		{ fieldname: "total", label: "Total", kind: "number" },
	],
	operators: [
		{ op: "is", value: "one", kinds: ["choice", "date", "number"] },
		{ op: "is_one_of", value: "list", kinds: ["choice"] },
		{ op: "at_most", value: "one", kinds: ["date", "number"] },
		{ op: "is_set", value: "none", kinds: ["date"] },
	],
	max_list_values: 20,
};
const build = (...types) =>
	types.reduce((steps, t) => [...steps, newStep(t, steps, steps.length, "manual")], []);
function reminder() {
	const steps = build("erp.list");
	steps[0].params = { doctype: "Sales Invoice", fields: ["name", "contact_email"], limit: 50 };
	steps.push(newStep("think.json", steps, 1, "manual"));
	steps.push(newStep("erp.send_email", steps, 2, "manual"));
	return steps;
}

describe("the order of steps", () => {
	it("keeps changes last and lets only a notice follow them", () => {
		const steps = reminder();
		expect(mayStand("erp.update", steps, 1)).toBe(false);
		expect(mayStand("erp.update", steps, 2)).toBe(true);
		expect(mayStand("erp.list", steps, 3)).toBe(false);
		expect(mayStand("notify.owner", steps, 3)).toBe(true);
	});

	it("works a second change on the texts, not on what the first change made", () => {
		const steps = build("erp.list", "think.json", "erp.create_draft", "app.act");
		expect(steps[3].params.input_from).toBe("text");
	});

	it("puts a check on the line between two steps, and closes the line when it goes", () => {
		const steps = reminder();
		const check = newStep("check.rule", steps, 1, "manual");
		const longer = insertStep(steps, 1, check);
		expect(longer[2].params.input_from).toBe("checked");
		expect(removeStep(longer, check.key)[1].params.input_from).toBe("found");
	});

	it("gives two steps of one type different names", () => {
		expect(build("erp.list", "erp.list").map((s) => s.out)).toEqual(["found", "found_2"]);
	});
});

describe("what is saved", () => {
	it("adds the record's ID and the names check to a text that feeds a change", () => {
		const think = toServer(reminder())[1].params;
		expect(think.output_schema.required).toEqual(["name", "message"]);
		expect(think.validators).toEqual(["names_and_numbers_from_input"]);
	});

	it("judges a text from outside against that text, and one only told not at all", () => {
		const told = build("erp.list", "think.json", "notify.owner");
		told[0].params.doctype = "ToDo";
		expect(toServer(told)[1].params.validators).toEqual([]);
		const call = [newStep("think.json", [], 0, "webhook")];
		call.push(newStep("erp.create_draft", call, 1, "webhook"));
		expect(toServer(call)[0].params.validators).toEqual(["found_in_text"]);
		expect(toServer(call)[0].params.output_schema.required).toEqual(["message"]);
		// a summary uses its own words, so without a change it is not judged
		expect(toServer(call.slice(0, 1))[0].params.validators).toEqual([]);
	});

	it("drops the found-in-text check when the step reads another step now", () => {
		const steps = build("erp.list", "think.json");
		steps[1].params.validators = ["found_in_text", "max_length:200"];
		expect(toServer(steps)[1].params.validators).toEqual(["max_length:200"]);
	});

	it("hides the added ID when the routine is opened again", () => {
		expect(answersOf(fromServer(toServer(reminder()))[1])).toEqual(["message"]);
	});

	it("keeps settings the page does not know", () => {
		const stored = [
			{
				step: "erp.create_draft",
				label: "x",
				out: "so",
				params: { rows: { table: "items" }, from_write: { a: "b" }, odd: 1 },
			},
		];
		expect(toServer(fromServer(stored))).toEqual(stored);
	});
});

describe("what a step hands on", () => {
	it("names only fields of records for a target, never of grouped rows", () => {
		const steps = reminder();
		expect(rootOf(steps, 2, "text").fields).toEqual(["name", "contact_email"]);
		const sums = build("erp.list", "code.method");
		sums[0].params.doctype = "ToDo";
		expect(rootOf(sums, 2, "result")).toBe(null);
	});

	it("gives the keys of a total and its count", () => {
		const steps = build("erp.list", "code.method");
		steps[0].params = { doctype: "Purchase Invoice", fields: ["supplier"] };
		steps[1].params.inputs = { key: "supplier" };
		expect(keysOf(steps, 2, "result").map((k) => k.name)).toEqual([
			"supplier",
			"total",
			"total_count",
		]);
	});

	it("still shows a source whose step was deleted, so the person sees what broke", () => {
		expect(sourcesFor([], 0, "manual", "gone")).toEqual([
			{ value: "gone", label: "Gone (not found)" },
		]);
	});

	it("tells when a total reads a shorter list than a run may read", () => {
		const steps = reminder();
		expect(shortList(steps, 1, "found")).toBe(null);
		steps[0].params.limit = 20;
		expect(shortList(steps, 1, "found")).toEqual({ limit: 20, step: 1 });
	});
});

describe("a new answer for a change", () => {
	it("replaces the made-up answer only while no step uses it", () => {
		const steps = reminder();
		expect(answersOf(giveAnswer(steps, "text", "description")[1])).toEqual([
			"message",
			"description",
		]);
		const free = steps.slice(0, 2);
		expect(answersOf(giveAnswer(free, "text", "description")[1])).toEqual(["description"]);
	});
});

describe("conditions", () => {
	it("goes to rows and back, a moving day included", () => {
		const filters = [
			["status", "in", ["Overdue"]],
			["due_date", "<=", "{{today+7}}"],
			["total", "<=", 5],
			["due_date", "is", "set"],
		];
		expect(filtersFromRows(rowsFromFilters(filters, FIELDS), FIELDS)).toEqual(filters);
	});

	it("reads the short stored form, and gives up on a test it cannot show", () => {
		expect(rowsFromFilters({ total: 5 }, FIELDS)).toHaveLength(1);
		expect(rowsFromFilters([["status", "like", "%x%"]], FIELDS)).toBe(null);
		expect(rowsFromFilters([["gone", "=", 1]], FIELDS)).toBe(null);
	});

	it("reads and writes days that move with the run", () => {
		for (const v of [
			"{{today}}",
			"{{today+7}}",
			"{{today-30}}",
			"{{month_start}}",
			"2026-12-23",
		])
			expect(dayValue(dayOf(v))).toBe(v);
	});
});

describe("the filter a block shows", () => {
	it("says every filter in full, also one the form cannot show", () => {
		// Catches: a routine approved for the wrong company because the flow never named it.
		const line = (filters) => filterLine({ params: { filters } }, FIELDS);
		expect(line(null)).toBe("");
		expect(line({ company: "Aerele (Demo)", status: ["in", ["To Bill", "To Deliver"]] })).toBe(
			"Only where Company is Aerele (Demo)\nand Status is one of To Bill, To Deliver"
		);
		expect(line([["Sales Order", "customer_name", "like", "A%"]])).toBe(
			"Only where Customer name like A%"
		);
	});
});

describe("the label of a step with a condition", () => {
	const fields = {
		...FIELDS,
		operators: [
			...FIELDS.operators,
			{ op: "less_than", value: "one", kinds: ["date", "number"] },
		],
	};
	const read = { step: "erp.list", out: "found", params: { doctype: "Sales Invoice" } };
	const step = (source, params) => ({
		step: "notify.owner",
		out: "",
		params: { input_from: source, ...params },
	});
	const only = (field, value) => ({ only_when: [[field, "<", value]] });

	it("says the test in the person's words", () => {
		const line = (test) => whenLine([read, step("found", test)], 1, fields);
		expect(line(only("total", 100000))).toBe("Total is less than 1,00,000");
		expect(line(only("due_date", "{{today-7}}"))).toBe(
			"Due Date is before 7 days before the run"
		);
	});

	it("names for Otherwise only the steps that test the same list", () => {
		const steps = [
			read,
			step("found", only("total", 5)),
			step("other", only("total", 5)),
			step("found", { otherwise: true }),
		];
		expect(whenLine(steps, 3, fields)).toBe("Otherwise: not taken by step 2");
	});
});

describe("a report step", () => {
	const report = (params = {}) => ({
		...newStep("erp.report", [], 0, "manual"),
		params: { report: "Dues", filters: {}, fields: ["party", "due"], ...params },
	});

	it("gives a writing step the whole report and every other step its lines", () => {
		const steps = [report()];
		expect(newStep("think.json", steps, 1, "manual").params.input_from).toBe("report");
		expect(newStep("code.method", steps, 1, "manual").params.input_from).toBe("report.rows");
		expect(sourcesFor(steps, 1, "manual").map((o) => o.value)).toEqual(["report.rows"]);
		expect(sourcesFor(steps, 1, "manual", "", true).map((o) => o.value)).toEqual([
			"report",
			"report.rows",
		]);
		expect(linesOf(steps, "report")).toBe("report.rows");
		expect(linesOf(steps, "other")).toBe("other");
		expect(keysOf(steps, 1, "report.rows").map((k) => k.name)).toEqual(["party", "due"]);
	});

	it("puts a check between the report and the step that read all of it", () => {
		const steps = [report()];
		steps.push(newStep("think.json", steps, 1, "manual"));
		const longer = insertStep(steps, 1, newStep("check.rule", steps, 1, "manual"));
		expect(longer[2].params.input_from).toBe("checked");
		expect(removeStep(longer, longer[1].key)[1].params.input_from).toBe("report");
	});

	it("says when a total covers only the lines the person asked for", () => {
		expect(shortList([report({ limit: 10 })], 1, "report.rows")).toEqual({
			limit: 10,
			step: 1,
		});
		expect(shortList([report()], 1, "report.rows")).toBe(null);
	});

	it("says every filter, a list and one the page does not know too", () => {
		const filters = {
			party: ["A", "B"],
			report_date: "{{today}}",
			company: "{{person.company}}",
		};
		const known = [{ fieldname: "report_date", label: "Report Date", kind: "date" }];
		expect(filterLine(report({ filters }), known)).toBe(
			"With Report Date is the day of the run\nand Party is A, B\nand Company is Your own company"
		);
	});

	it("names the filters that are needed and still empty", () => {
		const known = [
			{ fieldname: "company", label: "Company", reqd: 1 },
			{ fieldname: "party", label: "Party", reqd: 1 },
			{ fieldname: "range", label: "Range", reqd: 0 },
		];
		expect(missingFilters({ company: "Aerele", party: [] }, known)).toEqual(["Party"]);
	});

	it("keeps an order on a column that is not read", () => {
		const columns = [{ fieldname: "due", label: "Due", kind: "number" }];
		expect(orderChoices(["party"], columns, "due desc").map((o) => o.label)).toContain(
			"Due, largest first"
		);
	});
});

// Break: a routine whose agent makes the changes shows no "Asks you first" block, so the person never
// finds where it asks; or the page says "Always on" while its own steps write without asking.
describe("where the routine asks", () => {
	const at = (...names) => askPlace(names.map((step) => ({ step })));
	const always = (...names) => alwaysAsks(names.map((step) => ({ step })));

	it("sits before the first change or right after the agent that works", () => {
		expect(at("erp.list", "notify.owner")).toBe(-1);
		expect(at("agent.ask", "notify.owner")).toBe(-1);
		expect(at("erp.list", "erp.update")).toBe(1);
		expect(at("agent.task", "notify.owner")).toBe(1);
		expect(at("agent.task")).toBe(1);
		expect(at("agent.task", "think.json", "erp.update")).toBe(1);
		expect(at("erp.update", "agent.task")).toBe(0);
	});

	it("is locked on only when nothing in the routine can write without asking", () => {
		expect(always("agent.task", "notify.owner")).toBe(true);
		expect(always("agent.task", "erp.update")).toBe(false);
		expect(always("app.act")).toBe(true);
	});
});
