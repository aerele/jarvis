// What is still empty or broken in a step, in the words of its form, before the server is asked.
// The server's own sentence for these cases uses its code names ("needs these inputs: key").
// Every other rule stays the server's.
import { emptyFilter, isChange, keepIf, words } from "@/lib/routineBuilder";

// The form's label of each input a calculation needs. One name can mean another thing in another
// calculation, so a calculation may have its own.
const LABELS = {
	key: "One group for each",
	value: "Add up",
	due_date: "Due date",
	text: "Text to look in",
	level: "Order when stock is below",
	stock: "Stock now",
	qty: "Quantity",
	old: "Number before",
	new: "Number now",
	lines: "Lines to look in",
	code: "Item code",
	party: "One row for each",
	date: "Count the days from",
	amount: "Amount",
};
const OWN_LABELS = {
	join_rows: {
		key: "Match by",
		value: "Number to compare",
		other_key: "Match with, in the second list",
		other_value: "Compare with, in the second list",
	},
};
export const inputLabel = (method, name) =>
	(OWN_LABELS[method] || {})[name] || LABELS[name] || words(name);

// {number of the step: what to do}
export function blanks(steps, lists) {
	const out = {};
	steps.forEach((step, i) => {
		const text = blankOf(step, steps.slice(0, i), lists || {});
		if (text) out[i + 1] = text;
	});
	return out;
}

function blankOf(step, before, lists) {
	const p = step.params;
	return (
		sourceBlank(p, before) ||
		("doctype" in p && !p.doctype && step.step !== "erp.update" && "Pick a record type.") ||
		(BY_TYPE[step.step] && BY_TYPE[step.step](p, lists)) ||
		(isChange(step) && valueBlank(p)) ||
		""
	);
}

function sourceBlank(p, before) {
	for (const key of ["values_from", "input_from", "join_from", "body_from"]) {
		const head = String(p[key] || "").split(".")[0];
		// an email's body_from names a text of its item, not a step
		if (!head || head === "context" || (key === "body_from" && "input_from" in p)) continue;
		if (!before.some((s) => s.out === head))
			return "The step it worked on is gone. Pick another one.";
	}
	const feeds = "values_from" in p ? p.values_from : p.input_from;
	return ("values_from" in p || "input_from" in p) && !feeds && "Pick the step it works on.";
}

function valueBlank(p) {
	const empty = Object.entries(p.defaults || {}).find(([, v]) => v === "" || v == null);
	return empty && `Fill in the value of ${words(empty[0])}, or remove it.`;
}

export function reportBlank(p) {
	if (!p.report) return "Pick a report.";
	const empty = emptyFilter(p.filters);
	return empty ? `Fill in ${words(empty)}, or remove it.` : "";
}

const pairBlank = (pairs, doctype) => {
	const all = Object.entries(pairs || {});
	return (!all.length || all.some(([, key]) => !key)) && `Say how to find the ${doctype}.`;
};
const isSet = (p) =>
	(p.fields || []).length ||
	Object.keys(p.defaults || {}).length ||
	Object.keys(p.from_write || {}).length ||
	p.rows;
const appBlank = (p) => (!p.app && "Pick an app.") || (!p.action && "Pick what it does.");
function argBlank(p, lists, kind) {
	const app = (lists.apps || []).find((a) => a.key === p.app);
	const action = app && app[kind].find((a) => a.id === p.action);
	const filled = (a) =>
		![undefined, null, ""].includes((p.args || {})[a.name]) ||
		(p.args_from || {})[a.name] ||
		(kind === "changes" && (p.fields || []).includes(a.name));
	const empty = ((action && action.args) || []).find((a) => a.required && !filled(a));
	return empty && `Fill in ${empty.label}.`;
}

const BY_TYPE = {
	"erp.get": (p) => !p.name && !p.name_from && "Pick the record.",
	"erp.report": (p) =>
		reportBlank(p) || (!(p.fields || []).length && "Pick the columns to read."),
	"app.read": (p, lists) =>
		appBlank(p) ||
		argBlank(p, lists, "reads") ||
		(!(p.fields || []).length && "Name the values to keep."),
	"app.act": (p, lists) => appBlank(p) || argBlank(p, lists, "changes"),
	"agent.task": (p) => (!p.agent && "Pick an agent.") || (!p.task && "Write the task."),
	"agent.ask": (p) => (!p.agent && "Pick an agent.") || (!p.question && "Write the question."),
	"think.json": (p) => !p.prompt && "Say what to write.",
	"notify.owner": (p) => !p.template && !p.body_from && "Write the message.",
	"check.rule": (p) =>
		(p.rule === "required_fields" &&
			!(p.fields || []).length &&
			"Pick the fields that must have a value.") ||
		(/^keep_if:/.test(p.rule) && !keepIf(p.rule) && "Pick the number field to test."),
	"check.exists": (p) => pairBlank(p.match_from, p.doctype),
	"code.method": (p, lists) => {
		const calc = (lists.calculations || []).find((c) => c.name === p.method);
		if (p.method === "join_rows" && !p.join_from) return 'Fill in "Compare with".';
		const empty = ((calc && calc.inputs) || []).filter((name) => !(p.inputs || {})[name]);
		return (
			empty.length &&
			`Fill in ${empty.map((name) => `"${inputLabel(p.method, name)}"`).join(" and ")}.`
		);
	},
	"erp.create_draft": (p) => !isSet(p) && "Pick the fields to fill.",
	"erp.update": (p) =>
		(!p.doctype && "Pick a step that finds records. A total has no record to update.") ||
		(!isSet(p) && "Pick the fields to change."),
	"erp.upsert": (p) => pairBlank(p.key, p.doctype),
	"erp.send_email": (p) =>
		(!p.doctype && "Pick a step that finds or writes about records.") ||
		(!p.to && !p.to_from && "Pick who gets the email.") ||
		(!p.subject_from && "Pick the subject.") ||
		(!p.body_from && "Pick the message."),
};
