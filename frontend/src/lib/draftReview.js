// What the Review panel writes for a server draft: every field of the form, the empty required ones
// marked, the fields ERPNext fills in on save, and a child table cut to its first rows. Pure: no Vue,
// no DOM; relative imports only, so the desktop panel and the phone sheet draw the same thing.
import { isFieldMissing } from "./draftApply.js";
import { mainRuleStates } from "./mainRules.js";
import { deskHref, plainDate } from "./draftCardView.js";

// A table shows this many rows, then "Show all N items".
export const REVIEW_ROWS = 5;

// Number-like columns are right-aligned, like the grid in Desk.
const NUMERIC = new Set(["Int", "Float", "Currency", "Percent", "Rating"]);
export const isNumeric = (column) =>
	NUMERIC.has(column && column.fieldtype) || (column && column.control === "number");

const text = (v) => (v === null || v === undefined ? "" : String(v));
const TOTAL_LABELS = /^(grand total|total amount|total)$/i;

// One field as the read view draws it.
//   required   the label gets a red star
//   missing    required and empty: an empty red-bordered box, no placeholder
//   setOnSave  read-only and empty: ERPNext sets it when the record is saved
//   href       a Link field with a value is a record link
export function fieldReview(f, ruleRequired = false) {
	const raw = text(f.value).trim();
	const readOnly = !!f.read_only;
	const required = (!!f.reqd || !!f.serverMissing || ruleRequired) && !readOnly;
	const missing = isFieldMissing(f, ruleRequired);
	let value = raw;
	if (f.control === "date" || f.control === "datetime") value = plainDate(raw.replace("T", " "));
	if (f.control === "time") value = raw;
	const link = (f.control === "link" || f.fieldtype === "Link") && f.options && raw;
	return {
		fieldname: f.fieldname,
		label: f.label,
		required,
		missing,
		value,
		href: link ? deskHref(f.options, raw) : "",
		setOnSave: readOnly && raw === "",
		changed: !!f.changed,
		old: f.changed ? text(f.orig) : "",
	};
}

export const reviewFields = (model) => {
	const rules = mainRuleStates(model);
	return (model.fields || []).map((f) => fieldReview(f, rules[f.fieldname] === true));
};

// How many required values are still empty: main fields, plus a required cell of a row that has
// something in it (a blank row the form adds for an empty table is not a miss).
export function missingCount(model) {
	if (!model) return 0;
	let n = reviewFields(model).filter((f) => f.missing).length;
	for (const t of model.tables || []) {
		for (const row of t.rows || []) {
			const used = (t.columns || []).some((c) => text(row[c.fieldname]).trim() !== "");
			if (!used) continue;
			n += (t.columns || []).filter(
				(c) => c.reqd && !c.read_only && text(row[c.fieldname]).trim() === ""
			).length;
		}
	}
	return n;
}

// "Fill 1 required field" / "Fill 3 required fields", or "" when nothing is missing.
export const fillLine = (n) => (n > 0 ? `Fill ${n} required ${n === 1 ? "field" : "fields"}` : "");

// The total shown under a long table: the form's own total (a read-only "Grand Total" /
// "Total Amount" field), as ERPNext computed it. Never added up here.
export function reviewTotal(model) {
	const f = (model.fields || []).find((x) => TOTAL_LABELS.test(text(x.label)) && text(x.value));
	return f ? `Total ${text(f.value)}` : "";
}

// The rows of one table to draw: all of them when `all`, else the first REVIEW_ROWS.
export function visibleRows(rows, all) {
	return all ? rows : rows.slice(0, REVIEW_ROWS);
}
export const showAllLabel = (n) => (n > REVIEW_ROWS ? `Show all ${n} items` : "");
