// The routine page (routine builder) as plain functions: which steps exist and where they may
// stand, what each step hands on, and the shape of a step's settings. The server owns every rule
// (step_registry.check_steps judges each save); this only helps the person pick, and keeps every
// setting it does not know exactly as stored.
import { newKey, rowComplete, rowFromServer, rowsToServer } from "@/lib/startControls";

// type -> how the page shows it. `group` is the heading in the "Add a step" list.
export const STEP_TYPES = {
	"erp.list": { label: "Find records", icon: "search", group: "read", out: "found" },
	"erp.get": { label: "Open one record", icon: "file-text", group: "read", out: "record" },
	"erp.report": { label: "Run a report", icon: "bar-chart-2", group: "read", out: "report" },
	"app.read": { label: "Read an app", icon: "grid", group: "read", out: "messages" },
	"file.read": { label: "Read a file", icon: "file", group: "read", out: "file_text" },
	"think.json": { label: "Think and write", icon: "edit-3", group: "think", out: "text" },
	"check.rule": { label: "Check each item", icon: "filter", group: "think", out: "checked" },
	"check.exists": {
		label: "Skip if a record exists",
		icon: "minus-circle",
		group: "think",
		out: "left",
	},
	"code.method": { label: "Calculate", icon: "hash", group: "think", out: "result" },
	"agent.task": { label: "Give an agent a task", icon: "user", group: "tell", out: "task" },
	"agent.ask": {
		label: "Ask an agent",
		icon: "message-circle",
		group: "tell",
		out: "answer",
	},
	"notify.owner": { label: "Tell me", icon: "bell", group: "tell", out: "" },
	"erp.create_draft": {
		label: "Create drafts",
		icon: "file-plus",
		group: "change",
		out: "made",
	},
	"erp.update": { label: "Update records", icon: "edit", group: "change", out: "updated" },
	"erp.upsert": {
		label: "Find or create records",
		icon: "user-plus",
		group: "change",
		out: "kept",
	},
	"erp.send_email": { label: "Send emails", icon: "mail", group: "change", out: "" },
	"app.act": { label: "Change an app", icon: "send", group: "change", out: "" },
};
export const GROUPS = [
	{ key: "read", label: "Read" },
	{ key: "think", label: "Think and check" },
	{ key: "tell", label: "Ask and tell" },
	{ key: "change", label: "Make changes" },
];
const FIRST_LABELS = {
	manual: { label: "When I run it", icon: "play" },
	schedule: { label: "On a schedule", icon: "clock" },
	document_event: { label: "When a record changes", icon: "file-text" },
	state_reached: { label: "When a record reaches a state", icon: "filter" },
	app_event: { label: "When a connected app sends something", icon: "grid" },
	webhook: { label: "When a web address is called", icon: "zap" },
};
export const startType = (kind) => FIRST_LABELS[kind] || FIRST_LABELS.manual;

export const NAMES_RULE = "names_and_numbers_from_input";
export const FOUND_RULE = "found_in_text";
export const MAX_ITEMS = 50;

export const typeOf = (step) =>
	STEP_TYPES[step.step] || { label: step.step, icon: "circle", group: "read", out: "" };
export const isChange = (step) => typeOf(step).group === "change";
const isTell = (step) => step.step === "notify.owner";
// Emails and app changes ask first whatever the switch says.
export const alwaysAsks = (steps) =>
	steps.some((s) => s.step === "erp.send_email" || s.step === "app.act") ||
	(agentWorks(steps) && !steps.some(isChange));
// An agent that works on its own in a step: each change it wants to make asks first, always.
export const agentWorks = (steps) => steps.some((s) => s.step === "agent.task");
// The place of the "Asks you first" block: before the first change, or right after the first agent
// that works on its own, whichever comes first. -1: the routine changes nothing.
export function askPlace(steps) {
	const change = steps.findIndex(isChange);
	const agent = steps.findIndex((s) => s.step === "agent.task");
	const places = [change, agent < 0 ? -1 : agent + 1].filter((i) => i >= 0);
	return places.length ? Math.min(...places) : -1;
}

// ── the steps ───────────────────────────────────────────────────────────────────────────

export function fromServer(steps) {
	return (steps || []).map((s) => ({
		key: newKey(),
		step: s.step,
		label: s.label || "",
		out: s.out || "",
		params: JSON.parse(JSON.stringify(s.params || {})),
	}));
}

export const toServer = (steps) =>
	prepare(steps).map(({ step, label, out, params }) => ({ step, label, out, params }));

export const snapshot = (steps, title, askFirst, askOnTelegram = false) =>
	JSON.stringify([
		title,
		askFirst ? 1 : 0,
		askOnTelegram ? 1 : 0,
		steps.map(({ step, label, out, params }) => [step, label, out, params]),
	]);

function freeOut(base, steps) {
	const used = new Set(steps.map((s) => s.out));
	if (!used.has(base)) return base;
	let n = 2;
	while (used.has(`${base}_${n}`)) n += 1;
	return `${base}_${n}`;
}

// One button runs a routine (owner, 2026-12-24): "Try it" while the server refuses a real run (the
// routine makes changes on its own and no try of it is marked right, or its agent is a draft),
// else "Run now".
export const needsTry = (routine) =>
	!!routine.practice || (!routine.enabled && !!(routine.try && routine.try.must));

// May a step of this type stand at `index`? Changes go last; only a notice may follow them.
export function mayStand(type, steps, index) {
	if (type === "notify.owner") return true;
	if ((STEP_TYPES[type] || {}).group === "change")
		return steps.slice(index).every((s) => isChange(s) || isTell(s));
	return !steps.slice(0, index).some(isChange);
}

const TAKES_ALL = ["think.json", "agent.task", "agent.ask"];
export function newStep(type, steps, index, startKind) {
	const before = steps.slice(0, index);
	const t = STEP_TYPES[type];
	const from = [...before].reverse().find((s) => s.out && !isChange(s));
	const lines = from && from.step === "erp.report";
	// a report hands on its lines, its totals and its count: a writing step reads all three
	const whole = TAKES_ALL.includes(type);
	const input = from ? (lines && !whole ? `${from.out}.rows` : from.out) : "";
	const step = { key: newKey(), step: type, label: t.label, params: {} };
	step.out = t.out ? freeOut(t.out, steps) : "";
	const RECORD = ["document_event", "state_reached"];
	const EVENTS = ["webhook", "app_event"];
	const fed = input || (EVENTS.includes(startKind) ? "context.data" : "");
	const starts = {
		// the most a run reads: a total over a shorter list would miss records without a word
		"erp.list": () => ({ doctype: "", fields: ["name"], limit: MAX_ITEMS }),
		"erp.get": () => ({
			doctype: "",
			fields: ["name"],
			...(RECORD.includes(startKind) ? { name_from: "context.docname" } : {}),
		}),
		"erp.report": () => ({ report: "", filters: {}, fields: [], limit: MAX_ITEMS }),
		"think.json": () => ({
			prompt: "",
			input_from: fed,
			for_each: !!from && ["erp.list", "check.rule", "check.exists"].includes(from.step),
			output_schema: schemaOf(["message"]),
			validators: [],
		}),
		"check.rule": () => ({ rule: "required_fields", fields: [], input_from: fed }),
		"check.exists": () => ({
			input_from: fed,
			doctype: "",
			match_from: {},
			when_found: "skip",
		}),
		"code.method": () => ({ method: "group_sum", input_from: fed, inputs: {}, keep: "total" }),
		"app.read": () => ({ app: "", action: "", fields: [] }),
		"file.read": () => ({ from_record: true, max_pages: 20 }),
		"agent.task": () => ({ agent: "", task: "", ...(input ? { input_from: input } : {}) }),
		"agent.ask": () => ({ agent: "", question: "", ...(input ? { input_from: input } : {}) }),
		"notify.owner": () => ({ template: "", ...lastText(before) }),
		"erp.create_draft": () => ({ doctype: "", values_from: fed, fields: [], defaults: {} }),
		"erp.update": () => {
			const root = rootOf(steps, index, fed);
			return {
				doctype: root ? root.doctype : "",
				values_from: fed,
				name_from: "name",
				defaults: {},
			};
		},
		"erp.upsert": () => ({
			doctype: "",
			values_from: fed,
			key: {},
			when_found: "use",
			fields: [],
			defaults: {},
		}),
		"erp.send_email": () => {
			const root = rootOf(steps, index, fed);
			const has = keysOf(steps, index, fed).map((k) => k.name);
			return {
				input_from: fed,
				doctype: root ? root.doctype : "",
				name_from: "name",
				subject_from: has.includes("subject") ? "subject" : "",
				body_from: has.includes("message") ? "message" : "",
			};
		},
		"app.act": () => ({ app: "", action: "", input_from: fed }),
	};
	step.params = (starts[type] || (() => ({})))();
	return step;
}

// A check hands on the same items it got, so a check put between two steps goes on the line: what
// read the step before it now reads the check. Taken out, the line closes again.
const PASSES = ["check.rule", "check.exists"];
const repoint = (steps, from, to) =>
	steps.map((s) => {
		const params = { ...s.params };
		for (const k of ["input_from", "values_from"]) if (params[k] === from) params[k] = to;
		// a writing step may read the whole report, whose lines the check now stands behind
		if (`${params.input_from}.rows` === from) params.input_from = to;
		return { ...s, params };
	});
export function insertStep(steps, index, step) {
	const from = step.params.input_from;
	const after = steps.slice(index);
	const moved = PASSES.includes(step.step) && from ? repoint(after, from, step.out) : after;
	return [...steps.slice(0, index), step, ...moved];
}
// A step that writes about a report reads all of it again, totals too, once the check is gone.
function wholeAgain(before, s) {
	const { input_from: ref, for_each } = s.params;
	const report = before.find((x) => x.step === "erp.report" && `${x.out}.rows` === ref);
	const whole = report && TAKES_ALL.includes(s.step) && !for_each && whenKind(s) === "always";
	return whole ? { ...s, params: { ...s.params, input_from: report.out } } : s;
}
export function removeStep(steps, key) {
	const index = steps.findIndex((s) => s.key === key);
	const { step, out, params } = steps[index];
	const after = steps.slice(index + 1);
	const closed = PASSES.includes(step) ? repoint(after, out, params.input_from) : after;
	const before = steps.slice(0, index);
	return [
		...before,
		...closed.map((s, i) =>
			s.params.input_from === after[i].params.input_from ? s : wholeAgain(before, s)
		),
	];
}

// The newest text an earlier step wrote for the person: a notice sends one text, never a list.
function lastText(before) {
	const s = [...before]
		.reverse()
		.find(
			(x) => (x.step === "think.json" && !x.params.for_each) || x.step.startsWith("agent.")
		);
	if (!s) return {};
	const key = s.step === "think.json" ? answersOf(s)[0] : "text";
	return key ? { body_from: `${s.out}.${key}` } : {};
}

// ── a think step's answers ──────────────────────────────────────────────────────────────

const PROP = { type: "string" };
export const schemaOf = (names) => ({
	type: "object",
	required: [...names],
	properties: Object.fromEntries(names.map((n) => [n, { ...PROP }])),
});
// In the order of `required`: the server stores the keys of `properties` sorted by name.
function propsOf(step) {
	const { properties = {}, required = [] } = step.params.output_schema || {};
	const names = [...required.filter((n) => n in properties), ...Object.keys(properties)];
	return Object.fromEntries(names.map((n) => [n, properties[n]]));
}
// `name` repeats the record's ID so the engine knows which record a text is about. The page adds
// it by itself (prepare), so the person never sees it.
export const answersOf = (step) =>
	Object.keys(propsOf(step)).filter(
		(k) => k !== "name" || !(step.params.validators || []).includes(NAMES_RULE)
	);

export function withAnswers(step, names) {
	const old = propsOf(step);
	const kept = old.name && !answersOf(step).includes("name") ? ["name"] : [];
	const all = [...kept, ...names];
	return {
		...step,
		params: {
			...step.params,
			output_schema: {
				...(step.params.output_schema || {}),
				type: "object",
				required: all,
				properties: Object.fromEntries(all.map((n) => [n, old[n] || { ...PROP }])),
			},
		},
	};
}

export const answerKey = (text) =>
	String(text || "")
		.trim()
		.toLowerCase()
		.replace(/[^a-z0-9]+/g, "_")
		.replace(/^_+|_+$/g, "")
		.replace(/^(\d)/, "a_$1")
		.slice(0, 40);

export const words = (key) => {
	const s = String(key || "")
		.replace(/_/g, " ")
		.trim();
	return s ? s[0].toUpperCase() + s.slice(1) : "";
};

// Before a save: a think step whose text feeds a change must repeat the record's ID and pass the
// names check, or the engine refuses the change. A text about what started the run (a web call, an
// app's message) has no record: each value must be found in that text instead.
export function prepare(steps) {
	const out = steps.map((s) => ({ ...s, params: { ...s.params } }));
	// "found in the text" judges only what started the run, so it goes when the step reads a step
	for (const s of out.filter((x) => x.step === "think.json" && !fromStart(x)))
		if ((s.params.validators || []).includes(FOUND_RULE))
			s.params.validators = s.params.validators.filter((v) => v !== FOUND_RULE);
	for (const change of out.filter(isChange)) {
		let ref = sourceRef(change);
		for (let hop = 0; ref && hop < out.length; hop += 1) {
			const i = out.findIndex((s) => s.out && s.out === ref.split(".")[0]);
			if (i < 0) break;
			const s = out[i];
			if (s.step === "think.json" && rootOf(out, i, s.params.input_from)) {
				const rules = s.params.validators || [];
				const props = propsOf(s);
				const names = Object.keys(props);
				out[i] = {
					...s,
					params: {
						...s.params,
						validators: rules.includes(NAMES_RULE) ? rules : [...rules, NAMES_RULE],
						output_schema: names.includes("name")
							? s.params.output_schema
							: {
									...s.params.output_schema,
									required: [
										"name",
										...(s.params.output_schema?.required || names),
									],
									properties: { name: { ...PROP }, ...props },
							  },
					},
				};
			} else if (s.step === "think.json" && fromStart(s))
				out[i].params.validators = [
					...new Set([...(s.params.validators || []), FOUND_RULE]),
				];
			ref = sourceRef(s);
		}
	}
	return out;
}

const fromStart = (s) => String(s.params.input_from || "").startsWith("context");
const sourceRef = (s) => s.params.values_from || s.params.input_from || "";

// ── what a step hands on ────────────────────────────────────────────────────────────────

const CALC_NEW_ROWS = ["group_sum", "total_per", "ageing_buckets"];

// The step's items as `[{name, doctype?}]`; `doctype` lets the page show the field's own label.
export function keysOf(steps, index, ref, start) {
	const head = String(ref || "").split(".")[0];
	if (head === "context") return ((start && start.fields) || []).map((name) => ({ name }));
	const i = steps.slice(0, index).findIndex((s) => s.out && s.out === head);
	if (i < 0) return [];
	const s = steps[i];
	const p = s.params;
	const above = () => keysOf(steps, i, p.input_from, start);
	if (s.step === "erp.list" || s.step === "erp.get")
		return [...new Set(["name", ...(p.fields || [])])].map((name) => ({
			name,
			doctype: p.doctype,
		}));
	if (s.step === "think.json") return Object.keys(propsOf(s)).map((name) => ({ name }));
	if (s.step === "check.rule" || s.step === "check.exists") return above();
	if (s.step === "code.method") {
		const inputs = p.inputs || {};
		if (!CALC_NEW_ROWS.includes(p.method)) {
			const kind = String(p.method).startsWith("match_") ? "text" : "number";
			return [...above(), { name: p.keep, kind }];
		}
		const by = above().find((k) => k.name === (inputs.key || inputs.party));
		const more = { group_sum: [`${p.keep}_count`], ageing_buckets: BUCKETS }[p.method] || [];
		return [by, ...[p.keep, ...more].map((name) => ({ name, kind: "number" }))].filter(
			(k) => k && k.name
		);
	}
	if (s.step === "erp.report") return (p.fields || []).map((name) => ({ name, report: s.key }));
	if (s.step === "app.read") return (p.fields || []).map((name) => ({ name }));
	if (s.step === "file.read") return [{ name: "text" }, { name: "file_name" }];
	if (s.step.startsWith("agent.")) return [{ name: "text" }];
	return [];
}
const BUCKETS = ["bucket_1", "bucket_2", "bucket_3", "bucket_4"];

// The read step whose records the items of `ref` are: `{index, doctype, fields}` or null. A
// change takes its target and its address only from there, never from a written text.
export function rootOf(steps, index, ref) {
	const head = String(ref || "").split(".")[0];
	const i = steps.slice(0, index).findIndex((s) => s.out && s.out === head);
	if (i < 0) return null;
	const s = steps[i];
	const p = s.params;
	if (s.step === "erp.list" || s.step === "erp.get")
		return p.doctype
			? { index: i, doctype: p.doctype, fields: [...new Set(["name", ...(p.fields || [])])] }
			: null;
	if (s.step === "code.method" && CALC_NEW_ROWS.includes(p.method)) return null;
	if (["think.json", "check.rule", "check.exists", "code.method"].includes(s.step))
		return rootOf(steps, i, p.input_from);
	return null;
}

// How many records the list behind `ref` stops at, when the person set fewer than a run may read.
export function shortList(steps, index, ref) {
	const root = rootOf(steps, index, ref);
	const at = root ? root.index : reportOf(steps, index, ref);
	const step = steps[at];
	const reads = step && ["erp.list", "erp.report"].includes(step.step);
	const limit = reads ? step.params.limit ?? MAX_ITEMS : MAX_ITEMS;
	return limit < MAX_ITEMS ? { limit, step: at + 1 } : null;
}
// `ref`, or the lines of it when it is a whole report.
export const linesOf = (steps, ref) =>
	steps.some((s) => s.step === "erp.report" && s.out === ref && ref) ? `${ref}.rows` : ref;
// The place of the report whose lines the items of `ref` are, or -1.
function reportOf(steps, index, ref) {
	const head = String(ref || "").split(".")[0];
	const i = steps.slice(0, index).findIndex((s) => s.out && s.out === head);
	if (i < 0) return -1;
	const { step, params } = steps[i];
	if (step === "erp.report") return i;
	const passes = PASSES.includes(step) || step === "think.json" || step === "code.method";
	return passes && !CALC_NEW_ROWS.includes(params.method)
		? reportOf(steps, i, params.input_from)
		: -1;
}

// A change takes a text by name, so the writing step `out` must give an answer `name`. The first
// answer the page made up ("Message") makes room when no step uses it.
export function giveAnswer(steps, out, name) {
	const i = steps.findIndex((s) => s.out === out);
	if (i < 0 || answersOf(steps[i]).includes(name)) return steps;
	const now = answersOf(steps[i]);
	const others = JSON.stringify(steps.filter((_, n) => n !== i).map((s) => s.params));
	const spare = now.length === 1 && now[0] === "message" && !/["._]message"/.test(others);
	const next = withAnswers(steps[i], spare ? [name] : [...now, name]);
	return steps.map((s, n) => (n === i ? next : s));
}

export const stepName = (steps, i) => `${i + 1}. ${steps[i].label || typeOf(steps[i]).label}`;

// The earlier steps a step may read, as options; the call or event that started it comes first.
// Of a report a step takes the lines; with `whole` it may also take all of it, totals too.
export function sourcesFor(steps, index, startKind, current, whole = false) {
	const out = steps
		.slice(0, index)
		.map((s, i) => ({ s, i }))
		.filter(({ s }) => s.out && !isChange(s))
		.flatMap(({ s, i }) => {
			const label = stepName(steps, i);
			if (s.step !== "erp.report") return [{ value: s.out, label }];
			const lines = {
				value: `${s.out}.rows`,
				label: whole ? `${label}, only the lines` : label,
			};
			return whole ? [{ value: s.out, label }, lines] : [lines];
		});
	if (["webhook", "app_event"].includes(startKind))
		out.unshift({ value: "context.data", label: "What started the routine" });
	if (current && !out.some((o) => o.value === current))
		out.push({ value: current, label: `${words(current)} (not found)` });
	return out;
}

// ── conditions of a read: [[field, op, value]] <-> rows ─────────────────────────────────

const ENGINE = {
	is: "=",
	is_not: "!=",
	is_one_of: "in",
	is_not_one_of: "not in",
	greater_than: ">",
	at_least: ">=",
	less_than: "<",
	at_most: "<=",
};
const SCREEN = Object.fromEntries(Object.entries(ENGINE).map(([k, v]) => [v, k]));
const PLACEHOLDER = /^\{\{.*\}\}$/;

// Stored filters in either shape (a list of tests, or an object) as a list of tests.
function filterList(filters) {
	if (Array.isArray(filters)) return filters;
	return Object.entries(filters || {}).map(([f, v]) =>
		Array.isArray(v) ? [f, ...v] : [f, "=", v]
	);
}

// The rows, or null when a stored filter is one the rows cannot say (it is then kept as stored).
export function rowsFromFilters(filters, fields) {
	const list = filterList(filters);
	const rows = [];
	for (const item of list) {
		if (!Array.isArray(item) || item.length !== 3) return null;
		const [field, op, value] = item;
		const engine = String(op).toLowerCase();
		const f = fields.fields.find((x) => x.fieldname === field);
		if (!f) return null;
		if (engine === "is" && ["set", "not set"].includes(value)) {
			rows.push(
				rowFromServer({ field, op: value === "set" ? "is_set" : "is_not_set" }, fields)
			);
			continue;
		}
		const screen = SCREEN[engine];
		const known = fields.operators.find((o) => o.op === screen);
		if (!known || !known.kinds.includes(f.kind)) return null;
		if ((known.value === "list") !== Array.isArray(value)) return null;
		const row = rowFromServer({ field, op: screen, value }, fields);
		// a day that moves with the run ({{today+7}}) is kept whole
		if (PLACEHOLDER.test(String(value))) row.value = String(value);
		rows.push(row);
	}
	return rows;
}

export const conditionsComplete = (rows, fields) =>
	rows.every((r) => PLACEHOLDER.test(r.value) || rowComplete(r, fields));

export const filtersFromRows = (rows, fields) =>
	rows.map((row) => {
		if (row.op === "is_set") return [row.field, "is", "set"];
		if (row.op === "is_not_set") return [row.field, "is", "not set"];
		if (PLACEHOLDER.test(row.value)) return [row.field, ENGINE[row.op], row.value];
		return [row.field, ENGINE[row.op], rowsToServer([row], fields)[0].value];
	});

// ── "Only when" and "Otherwise": the items of its list a step works on ──────────────────

const NO_WHEN = ["erp.report", "erp.list", "erp.get", "app.read", "file.read"];
export const mayHaveWhen = (step) =>
	!!STEP_TYPES[step.step] && !NO_WHEN.includes(step.step) && !PASSES.includes(step.step);
export const sourceKey = (step) =>
	["erp.create_draft", "erp.update", "erp.upsert"].includes(step.step)
		? "values_from"
		: "input_from";
export const whenKind = (step) =>
	step.params.otherwise ? "otherwise" : step.params.only_when ? "only" : "always";
// The two settings alone, for a form that starts a step's other settings again.
export const whenOf = ({ only_when, otherwise }) => ({
	...(only_when ? { only_when } : {}),
	...(otherwise ? { otherwise } : {}),
});
// The numbers of the earlier steps with a condition on the same list: "otherwise" is what they left.
export const pathsBefore = (steps, index, ref) =>
	steps
		.slice(0, index)
		.map((s, i) => (s.params.only_when && sourceRef(s) === ref ? i + 1 : 0))
		.filter(Boolean);

// A value filled when the run starts that is no day, in words; "" for any other value.
export function filledWords(value) {
	const m = String(value ?? "").match(/^\{\{\s*(person|settings|ask)\.(\w+)\s*\}\}$/);
	if (!m) return "";
	return m[1] === "person" ? `Your own ${words(m[2]).toLowerCase()}` : words(m[2]);
}
const DAY_WORDS = {
	today: () => "the day of the run",
	after: (n) => `${n} days after the run`,
	before: (n) => `${n} days before the run`,
	week: () => "the start of this week",
	month: () => "the start of this month",
};
// The server's own words serve a number and a day at once ("less than / before"); a label says one.
const TEST_WORDS = {
	is: "is",
	is_not: "is not",
	is_one_of: "is one of",
	is_not_one_of: "is not one of",
	greater_than: "is more than",
	at_least: "is at least",
	less_than: "is less than",
	at_most: "is at most",
	is_set: "is set",
	is_not_set: "is empty",
};
const DAY_TEST_WORDS = {
	greater_than: "is after",
	at_least: "is on or after",
	less_than: "is before",
	at_most: "is on or before",
};
function valueWords(value, f) {
	if (Array.isArray(value)) return value.map((v) => valueWords(v, f)).join(", ");
	if (filledWords(value)) return filledWords(value);
	const { kind, days } = PLACEHOLDER.test(String(value)) ? dayOf(value) : {};
	if (DAY_WORDS[kind]) return DAY_WORDS[kind](days);
	if (f.kind === "number" && Number.isFinite(Number(value)))
		return Number(value).toLocaleString("en-IN");
	if (f.kind === "check") return Number(value) ? "Yes" : "No";
	return String(value);
}

// The label above a step's block, "" when the step always runs.
export function whenLine(steps, index, fields) {
	const step = steps[index];
	const kind = whenKind(step);
	if (kind === "always") return "";
	if (kind === "otherwise") {
		const before = pathsBefore(steps, index, sourceRef(step));
		const which = before.length > 1 ? `steps ${before.join(" and ")}` : `step ${before[0]}`;
		return before.length ? `Otherwise: not taken by ${which}` : "Otherwise";
	}
	const tests = step.params.only_when;
	const rows = fields && rowsFromFilters(tests, fields);
	if (!tests.length || (rows && !rows.length)) return "Only when";
	return tests.map((t) => testWords(t, fields)).join(", and ");
}

// Which records a step reads, in full, one test on a line, "" when it has no filter. A filter the page has no words for
// is shown as it is stored, never left out: the person approves what this says.
export function filterLine(step, fields) {
	if (step.step === "erp.report") return reportLine(step.params.filters, fields);
	const tests = filterList(step.params.filters);
	return tests.length
		? `Only where ${tests.map((t) => testWords(t, fields)).join("\nand ")}`
		: "";
}
// The set filters in the report's own order (a save sorts them by name), then the unknown ones.
export function filterOrder(values, fields) {
	const names = Object.keys(values || {});
	const known = (fields || []).map((f) => f.fieldname).filter((n) => names.includes(n));
	return [...known, ...names.filter((n) => !known.includes(n))];
}
// A report's filters are its settings, `{field: value}`: "Company is Aerele". A list holds the
// picked values. `fields` are the report's own filters, once they are read.
function reportLine(filters, fields) {
	const said = filterOrder(filters, fields).map((name) => {
		const value = filters[name];
		const f = (fields || []).find((x) => x.fieldname === name) || { label: words(name) };
		const text = value && typeof value === "object" && !Array.isArray(value);
		return `${f.label} is ${text ? JSON.stringify(value) : valueWords(value, f) || "not set"}`;
	});
	return said.length ? `With ${said.join("\nand ")}` : "";
}
function testWords(test, fields) {
	if (!Array.isArray(test) || test.length < 3) return JSON.stringify(test);
	const [field, op, value] = test.slice(-3);
	const f = ((fields && fields.fields) || []).find((x) => x.fieldname === field) || {
		label: words(field),
		kind: "",
	};
	const engine = String(op).toLowerCase();
	if (engine === "is")
		return `${f.label} ${TEST_WORDS[value === "set" ? "is_set" : "is_not_set"]}`;
	const screen = SCREEN[engine];
	const said = (f.kind === "date" && DAY_TEST_WORDS[screen]) || TEST_WORDS[screen] || op;
	return `${f.label} ${said} ${valueWords(value, f)}`;
}

// The filters a report must have that are not there or empty, by label.
const isEmpty = (v) => v === "" || v == null || (Array.isArray(v) && !v.length);
export const missingFilters = (values, filters) =>
	filters.filter((f) => f.reqd && isEmpty(values[f.fieldname])).map((f) => f.label);
export const emptyFilter = (values) => Object.keys(values || {}).find((k) => isEmpty(values[k]));

const WAY_WORDS = {
	number: ["smallest first", "largest first"],
	date: ["oldest first", "newest first"],
	text: ["A to Z", "Z to A"],
	unknown: ["lowest first", "highest first"],
};
// Each picked column in both orders: "Outstanding Amount, largest first".
export function orderChoices(names, columns, current) {
	const now = String(current || "").split(" ")[0];
	const all = now && !names.includes(now) ? [...names, now] : names;
	return [
		{ value: "none", label: "As in the report" },
		...all.flatMap((name) => {
			const c = columns.find((x) => x.fieldname === name) || {};
			const [up, down] = WAY_WORDS[c.kind] || WAY_WORDS.unknown;
			const label = c.label || words(name);
			return [
				{ value: `${name} desc`, label: `${label}, ${down}` },
				{ value: `${name} asc`, label: `${label}, ${up}` },
			];
		}),
	];
}

// ── days ────────────────────────────────────────────────────────────────────────────────

export const DAY_KINDS = [
	{ value: "today", label: "Day of the run" },
	{ value: "after", label: "Days after the run" },
	{ value: "before", label: "Days before the run" },
	{ value: "week", label: "Start of this week" },
	{ value: "month", label: "Start of this month" },
	{ value: "date", label: "A fixed date" },
];
export function dayOf(value) {
	const t = String(value || "");
	if (t === "{{today}}") return { kind: "today", days: "", date: "" };
	if (t === "{{week_start}}") return { kind: "week", days: "", date: "" };
	if (t === "{{month_start}}") return { kind: "month", days: "", date: "" };
	const m = t.match(/^\{\{today([+-])(\d+)\}\}$/);
	if (m) return { kind: m[1] === "+" ? "after" : "before", days: m[2], date: "" };
	return { kind: "date", days: "", date: t.slice(0, 10) };
}
export function dayValue({ kind, days, date }) {
	const n = Math.min(3650, Math.max(0, parseInt(days, 10) || 0));
	return {
		today: "{{today}}",
		week: "{{week_start}}",
		month: "{{month_start}}",
		after: `{{today+${n}}}`,
		before: `{{today-${n}}}`,
		date: date || "",
	}[kind];
}

// ── the field a rule compares: keep_if:<field><op><number> ──────────────────────────────

export function keepIf(rule) {
	const m = String(rule || "").match(/^keep_if:([A-Za-z_]\w*)(>=|<=|>|<)(-?[\d.]+)$/);
	return m ? { field: m[1], op: m[2], number: m[3] } : null;
}
export const COMPARE = [
	{ value: ">", label: "is more than" },
	{ value: ">=", label: "is at least" },
	{ value: "<", label: "is less than" },
	{ value: "<=", label: "is at most" },
];

// ── the block's second line ─────────────────────────────────────────────────────────────

export function blockLine(step, lists) {
	const p = step.params;
	const app = ((lists && lists.apps) || []).find((a) => a.key === p.app);
	const agent = ((lists && lists.agents) || []).find((a) => a.name === p.agent);
	const calc = ((lists && lists.calculations) || []).find((c) => c.name === p.method);
	const pick = "Not set up yet";
	const lines = {
		"erp.list": () => p.doctype && `${p.doctype}, at most ${Math.min(p.limit || 50, 50)}`,
		"erp.get": () => p.doctype,
		"erp.report": () => p.report,
		"app.read": () => p.app && `${app ? app.label : words(p.app)}, ${words(p.action)}`,
		"file.read": () =>
			p.from_record ? "From the record that starts it" : "From an earlier step",
		"think.json": () => answersOf(step).map(words).join(", "),
		"check.rule": () => {
			const k = keepIf(p.rule);
			if (k)
				return `Keep if ${words(k.field)} ${COMPARE.find((c) => c.value === k.op).label} ${
					k.number
				}`;
			return p.rule === "required_fields"
				? (p.fields || []).length && `Must have ${p.fields.map(words).join(", ")}`
				: words(p.rule);
		},
		"check.exists": () => p.doctype && `Looks for a ${p.doctype}`,
		"code.method": () => (calc ? calc.label : words(p.method)),
		"agent.task": () => agent && agent.label,
		"agent.ask": () => agent && agent.label,
		"notify.owner": () => "A message from this agent",
		"erp.create_draft": () => p.doctype && `Draft ${p.doctype}`,
		"erp.update": () => p.doctype,
		"erp.upsert": () => p.doctype,
		"erp.send_email": () =>
			p.to ? `To ${p.to}` : p.to_from && `To the ${words(p.to_from)} of each record`,
		"app.act": () => p.app && `${app ? app.label : words(p.app)}, ${words(p.action)}`,
	};
	return (lines[step.step] && lines[step.step]()) || pick;
}
