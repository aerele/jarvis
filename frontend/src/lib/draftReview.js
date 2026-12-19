// What the Review panel writes for a server draft: every field of the form, the empty required ones
// marked, the fields ERPNext fills in on save, and a child table cut to its first rows. Pure: no Vue,
// no DOM; relative imports only, so the desktop panel and the phone sheet draw the same thing.
import { isFieldMissing, isFieldRequired } from "./draftApply.js";
import { currencyOf, money } from "./draftFormat.js";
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
export function fieldReview(f, ruleRequired = false, ctx = {}) {
	const raw = text(f.value).trim();
	const readOnly = !!f.read_only;
	const required = isFieldRequired(f, ruleRequired);
	const missing = isFieldMissing(f, ruleRequired);
	let value = raw;
	if (f.control === "date" || f.control === "datetime") value = plainDate(raw.replace("T", " "));
	if (f.control === "time") value = raw;
	if (f.fieldtype === "Currency" && raw)
		value = money(raw, currencyOf(f, ctx.values, ctx.currency));
	// A Dynamic Link names its DocType in another field of the record.
	const target =
		f.fieldtype === "Dynamic Link" ? text((ctx.values || {})[f.options]) : f.options;
	const link =
		(f.control === "link" || f.fieldtype === "Link" || f.fieldtype === "Dynamic Link") &&
		target &&
		raw;
	return {
		fieldname: f.fieldname,
		label: f.label,
		required,
		missing,
		value,
		href: link ? deskHref(target, raw) : "",
		setOnSave: (readOnly || !required) && raw === "" && (readOnly || !!f.fills_on_save),
		changed: !!f.changed,
		old: f.changed ? text(f.orig) : "",
	};
}

export const reviewFields = (model) => {
	const rules = mainRuleStates(model);
	const values = Object.fromEntries((model.fields || []).map((f) => [f.fieldname, f.value]));
	const ctx = { values, currency: model.currency || "" };
	return (model.fields || []).map((f) => fieldReview(f, rules[f.fieldname] === true, ctx));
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
	if (!f) return "";
	const values = Object.fromEntries((model.fields || []).map((x) => [x.fieldname, x.value]));
	const shown =
		f.fieldtype === "Currency"
			? money(text(f.value), currencyOf(f, values, model.currency))
			: text(f.value);
	return `Total ${shown}`;
}

// The rows of one table to draw: all of them when `all`, else the first REVIEW_ROWS.
export function visibleRows(rows, all) {
	return all ? rows : rows.slice(0, REVIEW_ROWS);
}
export const showAllLabel = (n) => (n > REVIEW_ROWS ? `Show all ${n} items` : "");

// ---- sections: the read view is laid out as the DocType's form is ------------------------------------
// An empty optional field is hidden (the form lists what the record holds), and so is one ERPNext fills
// in on save (Series, Company, currencies, exchange rates) unless the form requires it. A required one
// and one that changed stay, since each says something the person must see.
export const isShown = (f) => f.required || f.missing || f.changed || f.value !== "" || !!f.href;

// The sections to draw, in the DocType's order (`model.layout`: Section and Tab Breaks with the
// fieldnames between them, from the server). Each is { key, label, fields, tables } where `tables` are
// fieldnames. A field or table the layout does not name (a rule-added one) goes in a last section with no
// heading, so nothing is hidden. Without a layout it is one section with no heading. A section with
// nothing to show is dropped.
export function reviewSections(model) {
	const fields = reviewFields(model).filter(isShown);
	const byName = Object.fromEntries(fields.map((f) => [f.fieldname, f]));
	const tableNames = new Set((model.tables || []).map((t) => t.fieldname));
	const used = new Set();
	const sections = [];
	let cur = null;
	const open = (label, key) => {
		cur = { key, label, fields: [], tables: [] };
		sections.push(cur);
	};
	for (const [i, e] of (model.layout || []).entries()) {
		if (e.fieldtype === "Section Break" || e.fieldtype === "Tab Break") {
			open(text(e.label), e.fieldname || `s${i}`);
			continue;
		}
		if (!cur) open("", "top");
		if (byName[e.fieldname] && !used.has(e.fieldname)) {
			cur.fields.push(byName[e.fieldname]);
			used.add(e.fieldname);
		} else if (tableNames.has(e.fieldname) && !used.has(e.fieldname)) {
			cur.tables.push(e.fieldname);
			used.add(e.fieldname);
		}
	}
	const rest = fields.filter((f) => !used.has(f.fieldname));
	const restTables = [...tableNames].filter((n) => !used.has(n));
	if (!sections.length || rest.length || restTables.length) {
		sections.push({ key: "rest", label: "", fields: rest, tables: restTables });
	}
	return sections.filter((s) => s.fields.length || s.tables.length);
}

// One row's cells as the read grid writes them: a money column as "₹ 4,72,780.00" (its own currency
// field, else the record's), every other cell as it was. `row` is the table row, `cells` its cells.
export function reviewCells(model, table, row, cells) {
	return (table.columns || []).map((c, i) => {
		const v = cells[i];
		if (c.fieldtype !== "Currency" || text(v).trim() === "") return v;
		return money(v, currencyOf(c, row || {}, model.currency || ""));
	});
}
