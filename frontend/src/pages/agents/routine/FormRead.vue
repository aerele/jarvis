<template>
	<template v-if="isRecord">
		<FormRow label="Record type">
			<RecordTypePicker data-doctype :modelValue="p.doctype" @update:modelValue="pickType" />
		</FormRow>
		<template v-if="p.doctype">
			<FormRow v-if="step.step === 'erp.get'" label="Which one">
				<Select
					class="w-full"
					:modelValue="which"
					:options="whichOptions"
					@update:modelValue="pickWhich"
				/>
				<RecordTypePicker
					v-if="which === 'fixed'"
					:key="p.doctype"
					class="mt-2"
					:doctype="p.doctype"
					:modelValue="p.name"
					placeholder="Pick the record"
					@update:modelValue="(name) => patch({ name })"
				/>
			</FormRow>
			<FormRow v-else label="Only where">
				<ConditionRows
					:key="p.doctype"
					:filters="p.filters"
					:fields="record?.data?.conditions"
					:error="record?.error"
					@update:filters="(filters) => patch({ filters })"
					@ready="(ok) => emit('ready', ok)"
				/>
			</FormRow>
			<FormRow label="Fields to read" hint="Later steps can use only these fields.">
				<FieldChips
					:modelValue="p.fields || []"
					:options="readOptions"
					locked="name"
					@update:modelValue="(fields) => patch({ fields })"
				/>
			</FormRow>
			<div v-if="step.step === 'erp.list'" class="flex gap-4">
				<FormRow class="min-w-0 flex-[1.618]" label="Order by">
					<div class="flex gap-2">
						<div class="min-w-0 flex-1">
							<Combobox
								class="w-full"
								:options="readOptions"
								:modelValue="order.field || null"
								placeholder="Any order"
								open-on-focus
								open-on-click
								@update:modelValue="
									(v) => patch({ order_by: `${v} ${order.way}` })
								"
							/>
						</div>
						<Select
							v-if="order.field"
							class="w-24 shrink-0"
							:modelValue="order.way"
							:options="WAYS"
							@update:modelValue="(v) => patch({ order_by: `${order.field} ${v}` })"
						/>
					</div>
				</FormRow>
				<FormRow class="min-w-0 flex-1" label="At most">
					<TextInput
						type="number"
						min="1"
						max="50"
						:modelValue="p.limit ?? 50"
						@update:modelValue="
							(v) =>
								patch({ limit: Math.min(50, Math.max(1, parseInt(v, 10) || 1)) })
						"
					/>
				</FormRow>
			</div>
			<p v-if="step.step === 'erp.list'" class="text-p-sm text-ink-gray-6">
				A run reads at most 50 records.
			</p>
		</template>
	</template>

	<template v-else-if="step.step === 'app.read'">
		<FormRow label="App">
			<Select
				class="w-full"
				:modelValue="p.app || undefined"
				:options="apps"
				placeholder="Pick an app"
				@update:modelValue="(app) => patch({ app, action: '', args: {}, fields: [] })"
			/>
		</FormRow>
		<p v-if="!apps.length" class="text-p-sm text-ink-gray-7">
			Connect an app to this agent first, in the agent's Apps.
		</p>
		<FormRow v-if="p.app" label="What to read">
			<Select
				class="w-full"
				:modelValue="p.action || undefined"
				:options="actions.map((a) => ({ value: a.id, label: a.label }))"
				placeholder="Pick what to read"
				@update:modelValue="pickAction"
			/>
		</FormRow>
		<FormRow
			v-for="a in action?.args || []"
			:key="a.name"
			:label="a.required ? `${a.label} *` : a.label"
			:hint="a.help"
		>
			<AppArg
				:arg="a"
				:modelValue="(p.args || {})[a.name]"
				@update:modelValue="(v) => setArg(a.name, v)"
			/>
		</FormRow>
		<FormRow
			v-if="p.action"
			label="Values to keep"
			hint="The names the app gives, with a comma between them. Try it once: a wrong name shows you the right ones."
		>
			<TextInput
				:modelValue="(p.fields || []).join(', ')"
				@change="(e) => patch({ fields: names(e.target.value) })"
			/>
		</FormRow>
		<FormRow
			v-if="p.action"
			label="Where the list is in the answer"
			hint="Leave it empty when the app gives one list."
		>
			<TextInput :modelValue="p.items || ''" @change="(e) => setItems(e.target.value)" />
		</FormRow>
	</template>

	<template v-else>
		<p v-if="p.input_from" class="text-p-base text-ink-gray-7">
			This reads the file that an earlier step found. Saving here keeps it.
		</p>
		<p v-else class="text-p-base text-ink-gray-7">
			Reads the PDF or text file attached to the record that starts the routine.
		</p>
		<p v-if="p.from_record && !isRecordStart" class="text-p-sm text-ink-amber-3">
			This needs a routine that starts from a record. Change how it starts.
		</p>
		<FormRow label="Read at most this many pages">
			<TextInput
				type="number"
				min="1"
				max="20"
				:modelValue="p.max_pages ?? 20"
				@update:modelValue="
					(v) => patch({ max_pages: Math.min(20, Math.max(1, parseInt(v, 10) || 1)) })
				"
			/>
		</FormRow>
	</template>
</template>

<script setup>
// The reading steps: find records, open one, read an app, read a file.
import { computed } from "vue";
import { Combobox, Select, TextInput } from "frappe-ui";
import AppArg from "./AppArg.vue";
import ConditionRows from "./ConditionRows.vue";
import FieldChips from "./FieldChips.vue";
import FormRow from "./FormRow.vue";
import RecordTypePicker from "./RecordTypePicker.vue";
import { stepName } from "@/lib/routineBuilder";
import { useRoutineForm } from "./useRoutineForm";

const props = defineProps({
	step: { type: Object, required: true },
	index: { type: Number, required: true },
});
const emit = defineEmits(["update", "ready", "write"]);
const { form, p, patch, without, steps, start } = useRoutineForm(props, emit);

const WAYS = [
	{ value: "asc", label: "Up" },
	{ value: "desc", label: "Down" },
];
const isRecord = computed(() => props.step.step.startsWith("erp."));
const isRecordStart = computed(() =>
	["document_event", "state_reached"].includes(start.value.kind)
);
const record = computed(() => form.fieldsOf(p.value.doctype));
const readOptions = computed(() =>
	(record.value?.data?.read || []).map((f) => ({ value: f.fieldname, label: f.label }))
);
const order = computed(() => {
	const [field, way] = String(p.value.order_by || "").split(" ");
	return { field, way: (way || "asc").toLowerCase() };
});
function pickType(doctype) {
	if (doctype === p.value.doctype) return;
	emit("ready", true);
	const params = { ...without("filters", "order_by", "name"), doctype, fields: ["name"] };
	emit("update", { ...props.step, params });
}

// "Open one record": the one that started the routine, one an earlier step names, or a fixed one.
const which = computed(() => (p.value.name_from ? p.value.name_from : "fixed"));
const whichOptions = computed(() => {
	const out = [{ value: "fixed", label: "Always the same record" }];
	if (isRecordStart.value || which.value === "context.docname")
		out.unshift({ value: "context.docname", label: "The record that starts the routine" });
	steps.value.slice(0, props.index).forEach((s, i) => {
		if (s.step !== "erp.get") return;
		for (const f of s.params.fields || []) {
			const meta = form
				.fieldsOf(s.params.doctype)
				?.data?.read.find((x) => x.fieldname === f);
			if (meta?.link_doctype === p.value.doctype)
				out.push({
					value: `${s.out}.${f}`,
					label: `${meta.label} of ${stepName(steps.value, i)}`,
				});
		}
	});
	if (!out.some((o) => o.value === which.value))
		out.push({ value: which.value, label: "From an earlier step" });
	return out;
});
const pickWhich = (v) =>
	emit("update", {
		...props.step,
		params: {
			...without("name", "name_from"),
			...(v === "fixed" ? { name: "" } : { name_from: v }),
		},
	});

const apps = computed(() => {
	const list = (form.lists.value?.apps || []).filter((a) => a.reads.length);
	const out = list.map((a) => ({ value: a.key, label: a.label }));
	if (p.value.app && !out.some((o) => o.value === p.value.app))
		out.push({ value: p.value.app, label: `${p.value.app} (not connected)` });
	return out;
});
const actions = computed(() => {
	const app = (form.lists.value?.apps || []).find((a) => a.key === p.value.app);
	const list = app ? app.reads : [];
	const now = p.value.action;
	return now && !list.some((a) => a.id === now)
		? [...list, { id: now, label: now, args: [] }]
		: list;
});
const action = computed(() => actions.value.find((a) => a.id === p.value.action));
// Gmail's search gives a list inside a list: the engine's own guide names these values.
const RECIPES = {
	search_threads: { items: "threads.messages", fields: ["from", "subject", "date", "snippet"] },
};
const pickAction = (id) =>
	emit("update", {
		...props.step,
		params: { ...without("items"), action: id, args: {}, fields: [], ...(RECIPES[id] || {}) },
	});
function setArg(name, value) {
	const args = { ...(p.value.args || {}) };
	if (value === "" || value == null) delete args[name];
	else args[name] = value;
	patch({ args });
}
const names = (text) => [
	...new Set(
		text
			.split(",")
			.map((x) => x.trim())
			.filter(Boolean)
	),
];
const setItems = (v) =>
	v.trim()
		? patch({ items: v.trim() })
		: emit("update", { ...props.step, params: without("items") });
</script>
