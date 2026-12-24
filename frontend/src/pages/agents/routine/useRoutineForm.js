// What every step form shares: the steps, where this step stands, the lists of the server, and the
// fields of a record type (read once per type). Provided by RoutineBuilder.vue.
import { computed, inject, reactive } from "vue";
import * as api from "@/api/agentsFramework";
import { errMessage } from "@/lib/errors";
import { keysOf, rootOf, sourcesFor, words } from "@/lib/routineBuilder";

export const ROUTINE_FORM = Symbol("routine form");

export function recordFieldStore(routineName) {
	const by = reactive({});
	return function fieldsOf(doctype) {
		if (!doctype) return null;
		if (!by[doctype]) {
			by[doctype] = { data: null, error: "" };
			api.getRecordFields(routineName(), doctype)
				.then((data) => (by[doctype].data = data))
				.catch((e) => (by[doctype].error = errMessage(e)));
		}
		return by[doctype];
	};
}

// The reports of the page: each one's filters, and its columns once it ran. `run` starts the
// report on the server, so only a form calls it, never the drawing of the flow.
export function reportStore(routineName) {
	const filters = reactive({});
	const columns = reactive({});
	const waiting = {};
	// one read per report; a failed one is asked again when the person picks it again
	function load(report) {
		if (!waiting[report] || filters[report].error) {
			filters[report] = { data: null, error: "" };
			waiting[report] = api
				.getReportSettings(routineName(), report)
				.then((data) => (filters[report].data = data))
				.catch((e) => (filters[report].error = errMessage(e)))
				.then(() => filters[report]);
		}
		return waiting[report];
	}
	async function run(report, values) {
		if (columns[report]?.loading) return;
		const asked = JSON.stringify(values);
		columns[report] = { ...columns[report], loading: true, asked, problem: "" };
		let out;
		try {
			const found = await api.getReportColumns(routineName(), report, values);
			out = { data: found.problem ? null : found.columns, problem: found.problem };
		} catch (e) {
			out = { data: null, problem: errMessage(e) };
		}
		columns[report] = { ...out, asked, loading: false };
	}
	return {
		search: (query) => api.searchReports(routineName(), query),
		load,
		settings(report) {
			if (!report) return null;
			if (!filters[report]) load(report);
			return filters[report];
		},
		columns: (report) => (report && columns[report]) || null,
		run,
	};
}

// What a condition on the items of `ref` may test, in the shape of a record's own conditions:
// `{data, error}`. Only what the earlier step hands on, so a field it does not read is not offered.
export function conditionFields(form, index, ref, read = true) {
	const keys = keysOf(form.steps.value, index, ref, form.start.value);
	const type = keys.find((k) => k.doctype)?.doctype;
	const record = type ? form.fieldsOf(type) : null;
	const operators = form.lists.value?.operators;
	if (record?.error) return { data: null, error: record.error };
	if (!operators || (type && !record.data)) return { data: null, error: "" };
	// a number test needs to know the column is a number, so wait for the report
	if (keys.some((k) => k.report && reportColumn(form, k, read) === undefined))
		return { data: null, error: "" };
	const known = record?.data.conditions.fields || [];
	const fields = keys.map((k) => {
		if (k.report) {
			const c = reportColumn(form, k, read);
			return {
				fieldname: k.name,
				label: c?.label || words(k.name),
				kind: c?.kind || "text",
			};
		}
		if (!k.doctype) return { fieldname: k.name, label: words(k.name), kind: k.kind || "text" };
		if (k.name === "name") return record.data.read.find((f) => f.fieldname === "name");
		return known.find((f) => f.fieldname === k.name);
	});
	return { data: { operators, fields: fields.filter(Boolean) }, error: "" };
}

// The column a key of a report step stands for, undefined while the report runs, null when unknown. With `read` a quick
// report runs once by itself, so a later step has the names even when the report's form was shut.
function reportColumn(form, key, read) {
	const { report, filters } = form.steps.value.find((s) => s.key === key.report)?.params || {};
	const now = form.reports.columns(report);
	if (now?.loading && !now.data) return undefined;
	const settings = read && !now ? form.reports.settings(report)?.data : null;
	if (settings && !settings.slow) form.reports.run(report, filters || {});
	return now?.data?.find((c) => c.fieldname === key.name) || null;
}

export function useRoutineForm(props, emit) {
	const form = inject(ROUTINE_FORM);
	const p = computed(() => props.step.params);
	const patch = (values) =>
		emit("update", { ...props.step, params: { ...props.step.params, ...values } });
	const without = (...keys) => {
		const params = { ...props.step.params };
		keys.forEach((k) => delete params[k]);
		return params;
	};
	const steps = computed(() => form.steps.value);
	const start = computed(() => form.start.value);
	const labelOf = (key) => {
		if (key.report) return reportColumn(form, key, true)?.label || words(key.name);
		const f = key.doctype && form.fieldsOf(key.doctype)?.data;
		const found = f && f.read.find((x) => x.fieldname === key.name);
		return found ? found.label : words(key.name);
	};
	const kindOf = (key) => {
		if (key.report) return reportColumn(form, key, true)?.kind || "";
		const f = key.doctype && form.fieldsOf(key.doctype)?.data;
		return (f && f.read.find((x) => x.fieldname === key.name)?.kind) || "";
	};
	// the keys an earlier step gives, as options with the field's own label
	const keyOptions = (ref, test = () => true) =>
		keysOf(steps.value, props.index, ref, start.value)
			.filter(test)
			.map((k) => ({ value: k.name, label: labelOf(k) }));
	const rootOptions = (ref, test = () => true) => {
		const root = rootOf(steps.value, props.index, ref);
		if (!root) return [];
		return root.fields
			.map((name) => ({ name, doctype: root.doctype }))
			.filter(test)
			.map((k) => ({ value: k.name, label: labelOf(k) }));
	};
	const sources = (current, whole) =>
		sourcesFor(steps.value, props.index, start.value.kind, current, whole);
	return { form, p, patch, without, steps, start, keyOptions, rootOptions, sources, kindOf };
}
