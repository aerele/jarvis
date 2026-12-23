<template>
	<FormRow
		:label="
			step.step === 'erp.send_email' ? 'Send one for each item of' : 'Do it for each item of'
		"
	>
		<Select
			class="w-full"
			data-source
			:modelValue="source || undefined"
			:options="inputs"
			placeholder="Pick a step"
			@update:modelValue="pickSource"
		/>
	</FormRow>
	<FormWhen
		:step="step"
		:index="index"
		@update="(s) => emit('update', s)"
		@ready="(ok) => emit('ready', ok)"
	/>
	<p v-if="!inputs.length" class="text-p-sm text-ink-amber-3">
		Add a step that finds or writes something first.
	</p>

	<template v-if="step.step === 'erp.send_email'">
		<FormRow label="To" :hint="toHint">
			<Select
				class="w-full"
				:modelValue="toKind"
				:options="toOptions"
				placeholder="Pick who gets it"
				@update:modelValue="pickTo"
			/>
			<TextInput
				v-if="toKind === 'fixed'"
				class="mt-2"
				type="email"
				aria-label="Email address"
				:modelValue="p.to || ''"
				@update:modelValue="(to) => patch({ to })"
			/>
		</FormRow>
		<FormRow label="Subject">
			<Select
				class="w-full"
				:modelValue="p.subject_from || undefined"
				:options="keyOptions(source)"
				placeholder="Pick a text"
				@update:modelValue="(v) => patch({ subject_from: v })"
			/>
		</FormRow>
		<FormRow label="Message">
			<Select
				class="w-full"
				:modelValue="p.body_from || undefined"
				:options="keyOptions(source)"
				placeholder="Pick a text"
				@update:modelValue="(v) => patch({ body_from: v })"
			/>
		</FormRow>
		<p class="text-p-sm text-ink-gray-6">Emails always ask you first.</p>
	</template>

	<template v-else-if="step.step === 'app.act'">
		<FormRow label="App">
			<Select
				class="w-full"
				:modelValue="p.app || undefined"
				:options="apps"
				placeholder="Pick an app"
				@update:modelValue="
					(app) =>
						emit('update', {
							...step,
							params: { app, action: '', input_from: p.input_from, ...whenOf(p) },
						})
				"
			/>
		</FormRow>
		<p v-if="!apps.length" class="text-p-sm text-ink-gray-7">
			Connect an app to this agent first, in the agent's Apps.
		</p>
		<FormRow v-if="p.app" label="What to do" :hint="action?.description">
			<Select
				class="w-full"
				:modelValue="p.action || undefined"
				:options="actions.map((a) => ({ value: a.id, label: a.label }))"
				placeholder="Pick what to do"
				@update:modelValue="
					(id) =>
						emit('update', {
							...step,
							params: {
								app: p.app,
								action: id,
								input_from: p.input_from,
								...whenOf(p),
							},
						})
				"
			/>
		</FormRow>
		<FormRow
			v-for="a in action?.args || []"
			:key="a.name"
			:label="a.required ? `${a.label} *` : a.label"
			:hint="a.help"
		>
			<div class="flex gap-2">
				<Select
					class="w-44 shrink-0"
					:aria-label="`Where ${a.label} comes from`"
					:modelValue="argFrom(a)"
					:options="argFroms(a)"
					@update:modelValue="(v) => setArg(a, v)"
				/>
				<AppArg
					v-if="argFrom(a) === 'fixed'"
					class="min-w-0 flex-1"
					:arg="a"
					:modelValue="(p.args || {})[a.name]"
					@update:modelValue="(v) => setArg(a, 'fixed', v)"
				/>
				<Select
					v-else-if="argFrom(a) === 'record'"
					class="min-w-0 flex-1"
					aria-label="Field"
					:modelValue="(p.args_from || {})[a.name] || undefined"
					:options="rootOptions(source)"
					placeholder="Pick a field"
					@update:modelValue="(v) => setArg(a, 'record', v)"
				/>
			</div>
		</FormRow>
		<p class="text-p-sm text-ink-gray-6">Changes in an app ask you first.</p>
	</template>

	<template v-else>
		<FormRow label="Record type">
			<RecordTypePicker
				v-if="step.step !== 'erp.update'"
				:modelValue="p.doctype"
				@update:modelValue="pickType"
			/>
			<div v-else class="text-base text-ink-gray-8">
				{{ p.doctype || "Pick a step that finds records" }}
			</div>
		</FormRow>
		<template v-if="p.doctype">
			<template v-if="step.step === 'erp.upsert'">
				<FormRow :label="`Find the ${p.doctype} where`">
					<PairRows
						:modelValue="p.key"
						:leftOptions="writeOptions"
						:rightOptions="keyOptions(source)"
						@update:modelValue="(key) => patch({ key })"
					/>
				</FormRow>
				<FormRow
					label="When it is found"
					:hint="
						canUpdate
							? ''
							: 'It can change the found record only when it finds it by a field that an earlier step read.'
					"
				>
					<Select
						class="w-full"
						:modelValue="p.when_found || 'use'"
						:options="whenFound"
						@update:modelValue="(v) => patch({ when_found: v })"
					/>
				</FormRow>
			</template>
			<FormRow
				:label="step.step === 'erp.update' ? 'Change these fields' : 'Fill these fields'"
			>
				<SetFields
					:doctype="p.doctype"
					:fields="record?.data"
					:error="record?.error"
					:taken="keyOptions(source).map((o) => o.value)"
					:given="
						step.step === 'erp.update'
							? required
							: [...given, ...Object.keys(p.key || {})]
					"
					:sourceStep="steps.findIndex((s) => s.out === source) + 1"
					:writer="writer"
					:names="p.fields || []"
					:defaults="p.defaults || {}"
					@change="({ names, defaults }) => patch({ fields: names, defaults })"
					@write="(name) => emit('write', { out: writer, name })"
				/>
			</FormRow>
			<p v-if="given.length" class="text-p-sm text-ink-gray-7">
				It also fills {{ given.map(words).join(", ") }}. That was set in the chat. Saving
				here keeps it.
			</p>
		</template>
		<p v-if="step.step === 'erp.create_draft'" class="text-p-sm text-ink-gray-6">
			It makes drafts only. You submit them.
		</p>
	</template>
</template>

<script setup>
// The steps that change something. Who or what a change is about always comes from a record a step
// read or from a fixed value, never from a written text; the engine refuses anything else.
import { computed } from "vue";
import { Select, TextInput } from "frappe-ui";
import AppArg from "./AppArg.vue";
import FormRow from "./FormRow.vue";
import FormWhen from "./FormWhen.vue";
import PairRows from "./PairRows.vue";
import RecordTypePicker from "./RecordTypePicker.vue";
import SetFields from "./SetFields.vue";
import { rootOf, sourceKey as keyOf, whenOf, words } from "@/lib/routineBuilder";
import { useRoutineForm } from "./useRoutineForm";

const props = defineProps({
	step: { type: Object, required: true },
	index: { type: Number, required: true },
});
const emit = defineEmits(["update", "ready", "write"]);
const { form, p, patch, without, steps, sources, keyOptions, rootOptions } = useRoutineForm(
	props,
	emit
);

const sourceKey = computed(() => keyOf(props.step));
const source = computed(() => p.value[sourceKey.value] || "");
// an agent's answer never feeds a change
const inputs = computed(() =>
	sources(source.value).filter((o) => {
		const s = steps.value.find((x) => x.out === o.value);
		return !s || !s.step.startsWith("agent.");
	})
);
// An update and an email are about the records themselves, so their type follows the step picked.
function pickSource(v) {
	const found = rootOf(steps.value, props.index, v);
	const follows = ["erp.update", "erp.send_email"].includes(props.step.step);
	patch({ [sourceKey.value]: v, ...(follows ? { doctype: found ? found.doctype : "" } : {}) });
}
const record = computed(() => form.fieldsOf(p.value.doctype));
const root = computed(() => rootOf(steps.value, props.index, source.value));
const writer = computed(() => {
	const s = steps.value.slice(0, props.index).find((x) => x.out === source.value);
	return s && s.step === "think.json" ? s.out : "";
});

const MAILISH = /mail/i;
const toKind = computed(() =>
	p.value.to_from ? p.value.to_from : p.value.to != null ? "fixed" : undefined
);
const toOptions = computed(() => {
	const fields = rootOptions(source.value, (k) => MAILISH.test(k.name));
	const now = p.value.to_from;
	if (now && !fields.some((f) => f.value === now))
		fields.push({ value: now, label: words(now) });
	return [...fields, { value: "fixed", label: "Always the same address" }];
});
const toHint = computed(() =>
	root.value && toOptions.value.length === 1
		? `To send to each record's own address, read its email field in step ${
				root.value.index + 1
		  }.`
		: ""
);
function pickTo(v) {
	const params = without("to", "to_from");
	emit("update", {
		...props.step,
		params: { ...params, ...(v === "fixed" ? { to: "" } : { to_from: v }) },
	});
}

const apps = computed(() => {
	const out = (form.lists.value?.apps || [])
		.filter((a) => a.changes.length)
		.map((a) => ({ value: a.key, label: a.label }));
	if (p.value.app && !out.some((o) => o.value === p.value.app))
		out.push({ value: p.value.app, label: `${p.value.app} (not connected)` });
	return out;
});
const actions = computed(() => {
	const list = (form.lists.value?.apps || []).find((a) => a.key === p.value.app)?.changes || [];
	const now = p.value.action;
	return now && !list.some((a) => a.id === now)
		? [...list, { id: now, label: words(now), args: [] }]
		: list;
});
const action = computed(() => actions.value.find((a) => a.id === p.value.action));
const argFrom = (a) =>
	a.name in (p.value.args || {})
		? "fixed"
		: a.name in (p.value.args_from || {})
		? "record"
		: (p.value.fields || []).includes(a.name)
		? "write"
		: "none";
const argFroms = (a) => [
	{ value: "none", label: "Leave it empty" },
	{ value: "fixed", label: "Always the same" },
	...(root.value ? [{ value: "record", label: "From the record" }] : []),
	...(writer.value && !a.target ? [{ value: "write", label: "Written by Jarvis" }] : []),
];
function setArg(a, from, value = "") {
	const args = { ...(p.value.args || {}) };
	const args_from = { ...(p.value.args_from || {}) };
	let fields = (p.value.fields || []).filter((f) => f !== a.name);
	delete args[a.name];
	delete args_from[a.name];
	if (from === "fixed") args[a.name] = value;
	if (from === "record") args_from[a.name] = value;
	if (from === "write") {
		fields = [...fields, a.name];
		emit("write", { out: writer.value, name: a.name });
	}
	const params = without("args", "args_from", "fields");
	if (Object.keys(args).length) params.args = args;
	if (Object.keys(args_from).length) params.args_from = args_from;
	if (fields.length) params.fields = fields;
	emit("update", { ...props.step, params });
}

const pickType = (doctype) =>
	doctype !== p.value.doctype &&
	emit("update", {
		...props.step,
		params: {
			...without("rows", "from_write"),
			doctype,
			fields: [],
			defaults: {},
			...(props.step.step === "erp.upsert" ? { key: {}, when_found: "use" } : {}),
		},
	});
const writeOptions = computed(() =>
	(record.value?.data?.write || []).map((f) => ({ value: f.fieldname, label: f.label }))
);
// Values set by the chat's richer settings (item rows, the record an earlier change made) stay.
const given = computed(() => [
	...(p.value.rows?.table ? [p.value.rows.table] : []),
	...Object.keys(p.value.from_write || {}),
]);
const required = computed(() =>
	(record.value?.data?.write || []).filter((f) => f.reqd).map((f) => f.fieldname)
);
const canUpdate = computed(() => {
	const keys = Object.values(p.value.key || {});
	return !!root.value && keys.length > 0 && keys.every((k) => root.value.fields.includes(k));
});
const whenFound = computed(() => [
	{ value: "use", label: "Leave it as it is" },
	...(canUpdate.value || p.value.when_found === "update"
		? [{ value: "update", label: "Update it" }]
		: []),
]);
</script>
