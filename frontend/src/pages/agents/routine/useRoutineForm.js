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

// What a condition on the items of `ref` may test, in the shape of a record's own conditions:
// `{data, error}`. Only what the earlier step hands on, so a field it does not read is not offered.
export function conditionFields(form, index, ref) {
	const keys = keysOf(form.steps.value, index, ref, form.start.value);
	const type = keys.find((k) => k.doctype)?.doctype;
	const record = type ? form.fieldsOf(type) : null;
	const operators = form.lists.value?.operators;
	if (record?.error) return { data: null, error: record.error };
	if (!operators || (type && !record.data)) return { data: null, error: "" };
	const known = record?.data.conditions.fields || [];
	const fields = keys.map((k) => {
		if (!k.doctype) return { fieldname: k.name, label: words(k.name), kind: k.kind || "text" };
		if (k.name === "name") return record.data.read.find((f) => f.fieldname === "name");
		return known.find((f) => f.fieldname === k.name);
	});
	return { data: { operators, fields: fields.filter(Boolean) }, error: "" };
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
		const f = key.doctype && form.fieldsOf(key.doctype)?.data;
		const found = f && f.read.find((x) => x.fieldname === key.name);
		return found ? found.label : words(key.name);
	};
	const kindOf = (key) => {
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
	const sources = (current) => sourcesFor(steps.value, props.index, start.value.kind, current);
	return { form, p, patch, without, steps, start, keyOptions, rootOptions, sources, kindOf };
}
