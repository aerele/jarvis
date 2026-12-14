// The Behavioural Learning values the in-chat create draft shows as its own values
// (card, Preview, Edit): the auto fills the person kept and the suggestions they
// chose with "Use it". A fill targets a header field ("payment_terms_template") or
// an item-row field ("items.0.warehouse"). `replaces` is the draft value a fill takes
// the place of; `copied_from`, when set, names the past record that value was copied
// from. Create sends the kept fields as `pattern_fields`; apply_action checks each
// against its pattern, keeps an edit
// made in the panel and leaves a cleared one blank
// (jarvis.learning.draft_fills.apply_draft_pattern_fields).
import { normKey } from "./draftModel.js";
import { PATTERN_FIELD } from "./toolDraftPanel.js";

// Fields ERPNext works out from the payment terms: when a fill replaces the terms
// the agent copied, the draft stops showing the agent's due date and schedule.
const TERMS_DERIVED = ["due_date", "payment_schedule"];

// "items.0.warehouse" -> { table: "items", idx: 0, field: "warehouse" }, else null.
export function splitRowKey(key) {
	const parts = String(key || "").split(".");
	if (parts.length !== 3 || !/^\d+$/.test(parts[1])) return null;
	return { table: parts[0], idx: Number(parts[1]), field: parts[2] };
}

// fills: { doctype, pattern_fills, pattern_suggestions, pattern_matches, skipped, used }
// or null. Matched values are already in the draft; Create sends them for tracking.
export function keptPatternFields(fills) {
	if (!fills) return [];
	const skipped = fills.skipped || [];
	const kept = (fills.pattern_fills || [])
		.map((x) => x.field)
		.filter((x) => !skipped.includes(x));
	const matched = (fills.pattern_matches || []).map((x) => x.field);
	return [...new Set([...kept, ...matched, ...(fills.used || [])])];
}

export function patternFieldValues(fills, action) {
	if (!fills || !action || action.doctype !== fills.doctype) return [];
	const kept = keptPatternFields(fills);
	return [...(fills.pattern_fills || []), ...(fills.pattern_suggestions || [])]
		.filter((x) => kept.includes(x.field))
		.map((x) => {
			const out = { field: x.field, value: x.value, label: x.label };
			if (x.replaces !== undefined && x.replaces !== null) out.replaces = x.replaces;
			return out;
		});
}

function sameField(f, x) {
	const keys = [normKey(f.fieldname), normKey(f.label)].filter(Boolean);
	return keys.includes(normKey(x.field)) || (x.label && keys.includes(normKey(x.label)));
}

function isTermsDerived(f) {
	return TERMS_DERIVED.some(
		(d) => normKey(f.fieldname) === normKey(d) || normKey(f.label) === normKey(d)
	);
}

// The action with the pattern values in it. A header field the agent did not
// propose is added; one it proposed is replaced only when the fill says so
// (`replaces`). An item-row value is written into that row. Never touches an update.
export function withPatternFields(action, fills) {
	if (!action || (action.verb && action.verb !== "create")) return action;
	const vals = patternFieldValues(fills, action);
	const dropsDueDate = (fills?.pattern_matches || []).some((x) => x.drop_due_date);
	if (!vals.length && !dropsDueDate) return action;
	let fields = [...(action.fields || [])];
	let values = action.values ? { ...action.values } : action.values;
	let tables = Array.isArray(action.tables)
		? action.tables.map((t) => ({ ...t, rows: (t.rows || []).map((r) => ({ ...r })) }))
		: action.tables;
	let changed = false;
	// Payment terms a fill writes bring their own due date.
	const termsWritten = dropsDueDate || vals.some((x) => x.field === "payment_terms_template");
	for (const x of vals) {
		const rk = splitRowKey(x.field);
		if (rk) {
			const t = (tables || []).find((tb) => tb.fieldname === rk.table);
			const row = t && t.rows[rk.idx];
			if (row && row[rk.field] !== x.value) {
				row[rk.field] = x.value;
				changed = true;
			}
			continue;
		}
		const i = fields.findIndex((f) => sameField(f, x));
		const inValues = values && Object.prototype.hasOwnProperty.call(values, x.field);
		if (i === -1 && !inValues) {
			fields.push({
				label: x.label || x.field,
				fieldname: x.field,
				value: x.value,
				[PATTERN_FIELD]: true,
			});
			changed = true;
			continue;
		}
		if (x.replaces === undefined) continue; // the agent's own value stays
		if (i !== -1 && fields[i].value !== x.value) {
			fields[i] = { ...fields[i], value: x.value };
			changed = true;
		}
		if (inValues && values[x.field] !== x.value) {
			values[x.field] = x.value;
			changed = true;
		}
	}
	if (termsWritten) {
		const before = fields.length;
		fields = fields.filter((f) => !isTermsDerived(f));
		changed = changed || fields.length !== before;
		for (const d of TERMS_DERIVED) {
			if (values && d in values) {
				delete values[d];
				changed = true;
			}
		}
	}
	if (!changed) return action;
	const out = { ...action, fields };
	if (values !== undefined) out.values = values;
	if (tables !== undefined) out.tables = tables;
	return out;
}
