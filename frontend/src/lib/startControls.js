// The simple start controls of a routine (U11, wave 18) as plain functions: the server's rows
// to what the screen holds, and back. The server owns every rule (agents-framework-contract SC1
// to SC8); this only shapes values, so a refusal comes back as the server's own sentence.

export const DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"];
export const REPEATS = [
	{ value: "daily", label: "Every day" },
	{ value: "weekdays", label: "Weekdays" },
	{ value: "weekly", label: "Chosen days" },
	{ value: "monthly", label: "Monthly" },
];
export const YES_NO = [
	{ value: "1", label: "Yes" },
	{ value: "0", label: "No" },
];

const text = (v) => (v == null ? "" : String(v));
const blank = (v) => !text(v).trim();

// ── condition rows ──────────────────────────────────────────────────────────────────────

let seq = 0;
export const newKey = () => `row${++seq}`;

export function fieldOf(fields, name) {
	return ((fields && fields.fields) || []).find((f) => f.fieldname === name) || null;
}

// The operators a field takes at this start kind (server order, server words).
export function opsFor(fields, field, startKind) {
	const f = typeof field === "string" ? fieldOf(fields, field) : field;
	if (!f) return [];
	return ((fields && fields.operators) || []).filter(
		(o) => (o.kinds || []).includes(f.kind) && (o.starts || []).includes(startKind)
	);
}

export const opOf = (fields, op) =>
	((fields && fields.operators) || []).find((o) => o.op === op) || null;

// "one" | "list" | "none": how many values the row takes.
export function takes(fields, row) {
	const o = opOf(fields, row.op);
	return o ? o.value : "none";
}

export function blankRow(fields, startKind) {
	const f = ((fields && fields.fields) || [])[0];
	const ops = f ? opsFor(fields, f, startKind) : [];
	return {
		key: newKey(),
		field: f ? f.fieldname : "",
		op: ops[0] ? ops[0].op : "",
		value: "",
		values: [],
	};
}

// A row of the server's filter.rows as the screen holds it.
export function rowFromServer(r, fields) {
	const f = fieldOf(fields, r.field);
	const row = { key: newKey(), field: r.field, op: r.op, value: "", values: [] };
	const kind = f ? f.kind : "text";
	const one = (v) =>
		kind === "check"
			? Number(v)
				? "1"
				: "0"
			: kind === "date"
			? text(v).slice(0, 10)
			: text(v);
	if (Array.isArray(r.value)) {
		if (kind === "choice") row.values = r.value.map(text);
		else row.value = r.value.map(text).join(", ");
	} else if (r.value != null) row.value = one(r.value);
	return row;
}

function typed(f, raw) {
	if (f.kind === "number") return Number(String(raw).trim());
	if (f.kind === "check") return Number(raw);
	if (f.kind === "choice") {
		const o = (f.options || []).find((x) => text(x.value) === text(raw));
		return o ? o.value : raw;
	}
	return String(raw).trim();
}

const commaList = (v) =>
	text(v)
		.split(",")
		.map((x) => x.trim())
		.filter(Boolean);

export function rowComplete(row, fields) {
	const f = fieldOf(fields, row.field);
	const n = takes(fields, row);
	if (!f || !row.op) return false;
	if (n === "none") return true;
	if (n === "list") {
		const items = f.kind === "choice" ? row.values : commaList(row.value);
		const max = fields.max_list_values || 20;
		if (!items.length || items.length > max) return false;
		return f.kind !== "number" || items.every((x) => Number.isFinite(Number(x)));
	}
	if (blank(row.value)) return false;
	return f.kind !== "number" || Number.isFinite(Number(String(row.value).trim()));
}

// The rows to send, in the server's shape. Call only when every row is complete.
export function rowsToServer(rows, fields) {
	return rows.map((row) => {
		const f = fieldOf(fields, row.field);
		const n = takes(fields, row);
		const out = { field: row.field, op: row.op };
		if (n === "one") out.value = typed(f, row.value);
		if (n === "list") {
			const items = f.kind === "choice" ? row.values : commaList(row.value);
			out.value = items.map((x) => typed(f, x));
		}
		return out;
	});
}

// ── schedule ────────────────────────────────────────────────────────────────────────────

export function scheduleFromServer(schedule) {
	const s = (schedule && schedule.simple) || {};
	const plain = s && !s.custom;
	return {
		repeat: (plain && s.repeat) || "daily",
		time: (plain && s.time) || "09:00",
		days: plain && s.repeat === "weekly" ? [...(s.days || [])] : [],
		dom: plain && s.day_of_month ? String(s.day_of_month) : "1",
		skip: !!(schedule && schedule.skip_holidays),
		holiday: (schedule && schedule.holiday_list) || "",
		touched: false,
	};
}

export function scheduleComplete(s) {
	if (!/^\d{2}:\d{2}$/.test(s.time || "")) return false;
	if (s.repeat === "weekly" && !s.days.length) return false;
	if (s.repeat === "monthly") {
		const d = Number(s.dom);
		if (!Number.isInteger(d) || d < 1 || d > 31) return false;
	}
	return true;
}

// `custom`: the stored schedule the controls cannot say. Untouched, no when-key is sent and the
// server keeps the stored one.
export function scheduleToServer(s, custom) {
	const out = { skip_holidays: s.skip ? 1 : 0 };
	if (s.skip && s.holiday) out.holiday_list = s.holiday;
	if (custom && !s.touched) return out;
	out.repeat = s.repeat;
	out.time = s.time;
	if (s.repeat === "weekly") out.days = DAYS.filter((d) => s.days.includes(d));
	if (s.repeat === "monthly") out.day_of_month = Number(s.dom);
	return out;
}

// ── app event ───────────────────────────────────────────────────────────────────────────

export const APP_ADVANCED = ["since_arg", "items", "id", "time", "fields"];

export function argText(arg, v) {
	if (v == null) return "";
	if (arg && arg.kind === "check") return v === true || v === 1 || v === "1" ? "1" : "0";
	return String(v);
}

export function argsFromServer(action, stored) {
	const out = {};
	for (const a of (action && action.args) || [])
		out[a.name] = argText(a, (stored || {})[a.name]);
	return out;
}

export function argsComplete(action, values) {
	return ((action && action.args) || []).every((a) => {
		const v = text(values[a.name]).trim();
		if (a.required && !v) return false;
		return a.kind !== "number" || !v || Number.isFinite(Number(v));
	});
}

export function argsToServer(action, values) {
	const out = {};
	for (const a of (action && action.args) || []) {
		const v = text(values[a.name]).trim();
		if (!v) continue;
		if (a.kind === "number") out[a.name] = Number(v);
		else if (a.kind === "check") out[a.name] = v === "1";
		else if (a.kind === "choice") {
			const o = (a.options || []).find((x) => text(x.value) === v);
			out[a.name] = o ? o.value : v;
		} else out[a.name] = v;
	}
	return out;
}
