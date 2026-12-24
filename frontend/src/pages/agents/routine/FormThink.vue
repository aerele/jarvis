<template>
	<FormRow
		v-if="step.step !== 'think.json' || inputs.length"
		:label="
			step.step === 'think.json'
				? 'Reads'
				: step.step === 'code.method'
				? 'Work on'
				: 'Check the items of'
		"
	>
		<Select
			class="w-full"
			data-input
			:modelValue="p.input_from || undefined"
			:options="inputs"
			placeholder="Pick a step"
			@update:modelValue="(v) => patch({ input_from: v })"
		/>
	</FormRow>
	<FormWhen
		v-if="mayHaveWhen(step)"
		:step="step"
		:index="index"
		@update="(s) => emit('update', s)"
		@ready="(ok) => emit('ready', ok)"
	/>
	<p v-if="!inputs.length" class="text-p-sm text-ink-amber-3">
		Add a step that finds or reads something first. This step works on what it finds.
	</p>

	<template v-if="step.step === 'think.json'">
		<FormRow label="What to write">
			<Textarea
				data-prompt
				:rows="5"
				:modelValue="p.prompt || ''"
				placeholder="Write a polite reminder. Say the amount and the due date."
				@update:modelValue="(v) => patch({ prompt: v })"
			/>
		</FormRow>
		<FormRow v-if="p.input_from && !p.input_from.startsWith('context')" label="Write">
			<Select
				class="w-full"
				:modelValue="p.for_each ? 'each' : 'all'"
				:options="EACH"
				@update:modelValue="pickEach"
			/>
		</FormRow>
		<FormRow
			label="Answers"
			hint="The parts it writes, for example Subject and Message. Later steps use them."
		>
			<div class="flex flex-col gap-2">
				<div v-for="(name, i) in answers" :key="i" class="flex gap-2">
					<TextInput
						class="min-w-0 flex-1"
						:aria-label="`Answer ${i + 1}`"
						:modelValue="words(name)"
						@change="(e) => rename(i, e.target.value)"
					/>
					<Button
						v-if="answers.length > 1"
						variant="ghost"
						icon="x"
						:label="`Remove ${words(name)}`"
						@click="setAnswers(answers.filter((_, n) => n !== i))"
					/>
				</div>
				<div>
					<Button
						variant="ghost"
						iconLeft="plus"
						label="Add an answer"
						@click="setAnswers([...answers, free()])"
					/>
				</div>
			</div>
		</FormRow>
	</template>

	<template v-else-if="step.step === 'check.rule'">
		<FormRow label="Keep an item when">
			<Select
				class="w-full"
				:modelValue="ruleKind"
				:options="RULES"
				@update:modelValue="pickRule"
			/>
		</FormRow>
		<div v-if="ruleKind === 'keep_if'" class="flex items-center gap-2">
			<Select
				class="min-w-0 flex-1"
				aria-label="Field"
				:modelValue="compare.field || undefined"
				:options="numberKeys"
				placeholder="Number field"
				@update:modelValue="(field) => setCompare({ field })"
			/>
			<Select
				class="w-36 shrink-0"
				aria-label="Test"
				:modelValue="compare.op"
				:options="COMPARE"
				@update:modelValue="(op) => setCompare({ op })"
			/>
			<TextInput
				class="w-24 shrink-0"
				type="number"
				aria-label="Number"
				:modelValue="compare.number"
				@update:modelValue="(number) => setCompare({ number })"
			/>
		</div>
		<FormRow v-else-if="ruleKind === 'required_fields'" label="Fields that must have a value">
			<FieldChips
				:modelValue="p.fields || []"
				:options="keyOptions(p.input_from)"
				@update:modelValue="(fields) => patch({ fields })"
			/>
		</FormRow>
		<FormRow v-else-if="ruleKind === 'max_length'" label="Longest text, in characters">
			<TextInput
				type="number"
				min="1"
				:modelValue="String(p.rule).split(':')[1]"
				@update:modelValue="(v) => patch({ rule: `max_length:${parseInt(v, 10) || 1}` })"
			/>
		</FormRow>
		<p class="text-p-sm text-ink-gray-6">
			Items that do not pass are left out. The run shows why.
		</p>
	</template>

	<template v-else-if="step.step === 'check.exists'">
		<FormRow label="Look for a">
			<RecordTypePicker
				:modelValue="p.doctype"
				@update:modelValue="
					(doctype) =>
						emit('update', {
							...step,
							params: { ...without('filters'), doctype, match_from: {} },
						})
				"
			/>
		</FormRow>
		<template v-if="p.doctype">
			<FormRow :label="`Find the ${p.doctype} where`">
				<PairRows
					:modelValue="p.match_from"
					:leftOptions="readOptions"
					:rightOptions="keyOptions(p.input_from)"
					@update:modelValue="(match_from) => patch({ match_from })"
				/>
			</FormRow>
			<FormRow label="And only where">
				<ConditionRows
					:key="p.doctype"
					:filters="p.filters"
					:fields="record?.data?.conditions"
					:error="record?.error"
					@update:filters="(filters) => patch({ filters })"
					@ready="(ok) => emit('ready', ok)"
				/>
			</FormRow>
		</template>
		<FormRow label="When one is found">
			<Select
				class="w-full"
				:modelValue="p.when_found || 'skip'"
				:options="FOUND"
				@update:modelValue="(v) => patch({ when_found: v })"
			/>
		</FormRow>
	</template>

	<template v-else>
		<FormRow label="Calculation">
			<Select
				class="w-full"
				data-method
				:modelValue="p.method"
				:options="calcs"
				@update:modelValue="pickCalc"
			/>
		</FormRow>
		<FormRow v-if="p.method === 'join_rows'" label="Compare with">
			<Select
				class="w-full"
				:modelValue="p.join_from || undefined"
				:options="sources(p.join_from)"
				placeholder="Pick the second list"
				@update:modelValue="(v) => patch({ join_from: v })"
			/>
		</FormRow>
		<FormRow
			v-for="name in calc?.inputs || []"
			:key="name"
			:label="inputLabel(p.method, name)"
		>
			<Select
				class="w-full"
				:data-calc-input="name"
				:modelValue="(p.inputs || {})[name] || undefined"
				:options="keyOptions(name.startsWith('other_') ? p.join_from : p.input_from)"
				placeholder="Pick a field"
				@update:modelValue="(v) => patch({ inputs: { ...p.inputs, [name]: v } })"
			/>
		</FormRow>
		<FormRow
			v-for="(rule, name) in calc?.settings || {}"
			:key="name"
			:label="SETTINGS[name] || words(name)"
		>
			<Select
				v-if="name === 'by_count'"
				class="w-full"
				:modelValue="(p.settings || {}).by_count ? '1' : '0'"
				:options="BY_COUNT"
				@update:modelValue="(v) => setSetting(name, v)"
			/>
			<TextInput
				v-else
				type="number"
				:modelValue="(p.settings || {})[name] ?? rule.default ?? ''"
				@update:modelValue="(v) => setSetting(name, v)"
			/>
		</FormRow>
		<FormRow label="Call the answer">
			<TextInput
				:modelValue="words(p.keep)"
				@change="(e) => patch({ keep: answerKey(e.target.value) || p.keep })"
			/>
		</FormRow>
		<p v-if="wholeList" class="text-p-sm text-ink-gray-6">
			{{
				short
					? `Step ${short.step} reads at most ${short.limit} records, so this covers only those.`
					: "For up to 50 records. If the step before finds more, the run stops and tells you."
			}}
		</p>
		<div v-if="calc?.example" class="rounded-lg bg-surface-gray-1 p-3">
			<div class="text-sm font-medium text-ink-gray-8">Example</div>
			<p class="mt-1 text-p-sm text-ink-gray-7">{{ calc.example }}</p>
		</div>
	</template>
</template>

<script setup>
// The steps that think, check and count.
import { computed } from "vue";
import { Button, Select, Textarea, TextInput } from "frappe-ui";
import ConditionRows from "./ConditionRows.vue";
import FieldChips from "./FieldChips.vue";
import FormRow from "./FormRow.vue";
import FormWhen from "./FormWhen.vue";
import PairRows from "./PairRows.vue";
import RecordTypePicker from "./RecordTypePicker.vue";
import {
	answerKey,
	answersOf,
	COMPARE,
	keepIf,
	linesOf,
	mayHaveWhen,
	shortList,
	whenKind,
	whenOf,
	withAnswers,
	words,
} from "@/lib/routineBuilder";
import { inputLabel } from "@/lib/routineBlanks";
import { useRoutineForm } from "./useRoutineForm";

const props = defineProps({
	step: { type: Object, required: true },
	index: { type: Number, required: true },
});
const emit = defineEmits(["update", "ready", "write"]);
const { form, p, patch, without, keyOptions, sources, kindOf } = useRoutineForm(props, emit);

const EACH = [
	{ value: "each", label: "One for each item" },
	{ value: "all", label: "One for all items together" },
];
const FOUND = [
	{ value: "skip", label: "Skip the item" },
	{ value: "keep", label: "Keep only that item" },
];
const RULES = [
	{ value: "keep_if", label: "A number passes a test" },
	{ value: "required_fields", label: "Fields have a value" },
	{ value: "max_length", label: "The text is not too long" },
	{ value: "no_price_promises", label: "The text promises no price" },
];
const SETTINGS = {
	top: "Show the first (0 is all)",
	by_count: "First in the list",
	edge_1: "First age, in days",
	edge_2: "Second age, in days",
	edge_3: "Third age, in days",
	tolerance: "Allowed difference",
};
const BY_COUNT = [
	{ value: "0", label: "The largest total" },
	{ value: "1", label: "The most items" },
];
const WHOLE = ["group_sum", "total_per", "ageing_buckets", "join_rows"];

const inputs = computed(() =>
	sources(
		p.value.input_from,
		props.step.step === "think.json" && !p.value.for_each && whenKind(props.step) === "always"
	)
);
const record = computed(() => form.fieldsOf(p.value.doctype));
const readOptions = computed(() =>
	(record.value?.data?.read || []).map((f) => ({ value: f.fieldname, label: f.label }))
);

const answers = computed(() => answersOf(props.step));
const setAnswers = (names) => emit("update", withAnswers(props.step, names));
const free = () => {
	let n = answers.value.length + 1;
	while (answers.value.includes(`answer_${n}`)) n += 1;
	return `answer_${n}`;
};
function rename(i, text) {
	const key = answerKey(text);
	if (!key || answers.value.some((a, n) => a === key && n !== i)) return;
	setAnswers(answers.value.map((a, n) => (n === i ? key : a)));
}

// one for each item: of a report that is one for each line
const pickEach = (v) =>
	patch({
		for_each: v === "each",
		...(v === "each" ? { input_from: linesOf(form.steps.value, p.value.input_from) } : {}),
	});

const ruleKind = computed(() => String(p.value.rule || "").split(":")[0]);
const compare = computed(() => keepIf(p.value.rule) || { field: "", op: ">", number: "0" });
const numberKeys = computed(() =>
	keyOptions(p.value.input_from, (k) => (!k.doctype && !kindOf(k)) || kindOf(k) === "number")
);
function pickRule(kind) {
	const rule = {
		keep_if: `keep_if:${numberKeys.value[0]?.value || ""}>0`,
		max_length: "max_length:500",
	}[kind];
	emit("update", { ...props.step, params: { ...without("fields"), rule: rule || kind } });
}
function setCompare(v) {
	const c = { ...compare.value, ...v };
	patch({ rule: `keep_if:${c.field}${c.op}${c.number === "" ? 0 : c.number}` });
}

const calcs = computed(() =>
	(form.lists.value?.calculations || [])
		// the same total without the count: shown only when a stored routine has it
		.filter((c) => c.name !== "total_per" || p.value.method === "total_per")
		.map((c) => ({ value: c.name, label: c.label }))
);
const calc = computed(() =>
	(form.lists.value?.calculations || []).find((c) => c.name === p.value.method)
);
const short = computed(() => shortList(form.steps.value, props.index, p.value.input_from));
const wholeList = computed(() => WHOLE.includes(p.value.method));
const pickCalc = (method) =>
	emit("update", {
		...props.step,
		params: {
			method,
			input_from: p.value.input_from,
			inputs: {},
			keep: KEEP[method] || "answer",
			...whenOf(p.value),
		},
	});
const KEEP = {
	group_sum: "total",
	ageing_buckets: "total",
	days_overdue: "days_overdue",
	percent_change: "change",
	credit_check: "over_limit",
	join_rows: "difference",
	reorder_qty: "order_qty",
	round_up_to_pack: "pack_qty",
	match_customer: "customer",
	match_supplier: "supplier",
	match_rows_to_items: "items",
	match_items_by_code: "item_code",
};
function setSetting(name, v) {
	const settings = { ...(p.value.settings || {}) };
	if (v === "") delete settings[name];
	else settings[name] = Number(v);
	patch({ settings });
}
</script>
