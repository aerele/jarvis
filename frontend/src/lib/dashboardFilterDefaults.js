// Pure helpers for the `$user_default` filter token and the declared filter set.
// The token is a save-time marker: the server turns it into the session user's
// default. The page must never show it, send it, or write it into a frame, so
// every consumer goes through the functions here.
import { FILTERS_BLOCK_RE } from "@/lib/dashboardSrcdoc";

export const USER_DEFAULT = "$user_default";

export function isToken(value) {
	return typeof value === "string" && value.trim() === USER_DEFAULT;
}

// Decide each filter's starting value from the declared defs and a seed
// ({fieldname: value} from the URL or the user's earlier picks). A def is a
// "lookup" (needs the server), "failed" (a saved view already knows the lookup
// failed) or settled. `rows` holds the token row to send for lookup and retry.
// -> {values, lookup: [fieldname], failed: [fieldname], rows: {fieldname: row}}
export function planFilterDefaults(defs, seed = {}) {
	const plan = { values: {}, lookup: [], failed: [], rows: {} };
	for (const d of defs || []) {
		const name = d.fieldname;
		const given = Object.prototype.hasOwnProperty.call(seed, name) ? seed[name] : undefined;
		if (given !== undefined && !isToken(given)) {
			plan.values[name] = String(given);
			continue;
		}
		const status = d.default_status;
		const kind = lookupKind(d, given !== undefined, status);
		plan.values[name] = kind === "value" ? String(d.default || "") : "";
		if (kind === "lookup") plan.lookup.push(name);
		if (kind === "failed") plan.failed.push(name);
		if (kind !== "value") plan.rows[name] = tokenRow(d);
	}
	return plan;
}

function lookupKind(def, tokenSeed, status) {
	if (status === "failed") return "failed";
	if (isToken(def.default)) return "lookup";
	if (tokenSeed && status === undefined) return "lookup";
	return "value";
}

function tokenRow(d) {
	return {
		fieldname: d.fieldname,
		label: d.label,
		fieldtype: d.fieldtype,
		options: d.options,
		reqd: d.reqd,
		default: USER_DEFAULT,
	};
}

// Identity of the declared filter set. The canvas and its host compute it from
// the same parsed defs, so a snapshot can be matched to the html it was made for.
export function defsKey(defs) {
	return JSON.stringify(
		(defs || []).map((d) => [d.fieldname, d.options, d.default, d.reqd ? 1 : 0])
	);
}

// Defs with each token default replaced by its resolved value ("" when none).
export function scrubDefs(defs, values = {}) {
	return (defs || []).map((d) =>
		isToken(d.default) ? { ...d, default: values[d.fieldname] || "" } : d
	);
}

// The copy of the html that goes into a frame: the saved html keeps the token,
// the rendered one carries the resolved value in its declaration.
export function scrubHtml(html, values = {}) {
	const text = String(html || "");
	const m = FILTERS_BLOCK_RE.exec(text);
	if (!m) return text;
	const parsed = parseBlock(m[2]);
	// Decide on the PARSED defaults: JSON can spell the token with an escape
	// (`\u0024user_default`) the raw text does not contain. Unparseable text
	// falls back to the raw check.
	const hasToken = parsed
		? parsed.filters.some((d) => isToken(d && d.default))
		: m[2].includes(USER_DEFAULT);
	if (!hasToken) return text;
	return text.replace(FILTERS_BLOCK_RE, (_all, open, body, close) => {
		return open + scrubBlock(body, parsed, values) + close;
	});
}

// -> the block's object with `filters` an array, or null when it is not that
function parseBlock(body) {
	try {
		const parsed = JSON.parse(body);
		return parsed && Array.isArray(parsed.filters) ? parsed : null;
	} catch (e) {
		return null;
	}
}

function scrubBlock(body, parsed, values) {
	if (!parsed) return body.split(USER_DEFAULT).join("");
	const out = { ...parsed, filters: scrubDefs(parsed.filters, values) };
	return JSON.stringify(out).replace(/</g, "\\u003c");
}

// What the frame serves as jarvis.filters(): {fieldname: {value, label}} for each
// declared filter. `labels` is the bar's {fieldname: {value, label}} of picked
// Link values; a label counts only for the value it was picked with, otherwise
// (default, URL) the raw value stands in. A token reads as empty: it is never
// a value.
export function appliedFilterValues(defs, values = {}, labels = {}) {
	const out = {};
	for (const d of defs || []) {
		const raw = values[d.fieldname];
		const value = raw == null || isToken(raw) ? "" : String(raw);
		const known = labels[d.fieldname];
		const label = known && known.value === value && known.label ? known.label : value;
		out[d.fieldname] = { value, label };
	}
	return out;
}

// `obj` without the given keys (an error-flag map minus the fields just resolved).
export function omitKeys(obj, names) {
	return Object.fromEntries(Object.entries(obj).filter(([k]) => !names.includes(k)));
}

// Filter names a source spec binds ({"$filter": name} in a value slot).
export function specFilterNames(spec) {
	const names = new Set();
	collect(spec, names);
	return names;
}

function collect(node, names) {
	if (!node || typeof node !== "object") return;
	if (!Array.isArray(node)) {
		const keys = Object.keys(node);
		if (keys.length === 1 && keys[0] === "$filter" && typeof node.$filter === "string") {
			names.add(node.$filter);
			return;
		}
	}
	for (const v of Object.values(node)) collect(v, names);
}
