<template>
	<template v-if="step.step === 'notify.owner'">
		<FormWhen
			:step="step"
			:index="index"
			own
			@update="(s) => emit('update', s)"
			@ready="(ok) => emit('ready', ok)"
		/>
		<FormRow label="Start the message with">
			<Textarea
				data-template
				:rows="3"
				:modelValue="p.template || ''"
				placeholder="These invoices are due this week:"
				@update:modelValue="(v) => patch({ template: v })"
			/>
		</FormRow>
		<FormRow
			label="Then add"
			:hint="
				texts.length > 1
					? ''
					: 'To send a list, add a Think and write step before this one. It turns the list into text.'
			"
		>
			<Select
				class="w-full"
				:modelValue="p.body_from || 'none'"
				:options="texts"
				@update:modelValue="pickBody"
			/>
		</FormRow>
		<div v-if="hasDrafts || p.review_drafts" class="flex items-center justify-between gap-4">
			<div>
				<div class="text-base text-ink-gray-8">Show the drafts it made</div>
				<div class="text-p-sm text-ink-gray-6">With buttons to open and submit them.</div>
			</div>
			<Switch
				:modelValue="!!p.review_drafts"
				@update:modelValue="(v) => patch({ review_drafts: v })"
			/>
		</div>
	</template>
	<template v-else>
		<FormRow label="Agent">
			<Select
				class="w-full"
				data-agent
				:modelValue="p.agent || undefined"
				:options="agents"
				placeholder="Pick an agent"
				@update:modelValue="(agent) => patch({ agent })"
			/>
		</FormRow>
		<ul
			v-if="refused.length"
			class="flex flex-col gap-1 text-p-sm text-ink-gray-6"
			data-refused
		>
			<li v-for="a in refused" :key="a.name">{{ a.label }}: {{ a[kind] }}</li>
		</ul>
		<FormRow :label="kind === 'task' ? 'Task' : 'Question'">
			<Textarea
				data-words
				:rows="4"
				:modelValue="p[textKey] || ''"
				@update:modelValue="(v) => patch({ [textKey]: v })"
			/>
		</FormRow>
		<FormRow label="Give it">
			<Select
				class="w-full"
				:modelValue="p.input_from || 'none'"
				:options="[
					{ value: 'none', label: 'Nothing else' },
					...sources(p.input_from, whenKind(step) === 'always'),
				]"
				@update:modelValue="pickInput"
			/>
		</FormRow>
		<FormWhen
			:step="step"
			:index="index"
			@update="(s) => emit('update', s)"
			@ready="(ok) => emit('ready', ok)"
		/>
		<div v-if="kind === 'task'" class="flex items-center justify-between gap-4">
			<div class="text-base text-ink-gray-8">It may use its computer</div>
			<Switch
				:modelValue="!!p.allow_computer"
				@update:modelValue="(v) => patch({ allow_computer: v })"
			/>
		</div>
		<p class="text-p-sm text-ink-gray-6">
			The routine waits for the answer. Its answer can be shown to you or read by a writing
			step. It never feeds a change.
		</p>
	</template>
</template>

<script setup>
// The steps that talk: tell the person, give an agent a task, ask an agent.
import { computed } from "vue";
import { Select, Switch, Textarea } from "frappe-ui";
import FormRow from "./FormRow.vue";
import FormWhen from "./FormWhen.vue";
import { answersOf, stepName, whenKind, words } from "@/lib/routineBuilder";
import { useRoutineForm } from "./useRoutineForm";

const props = defineProps({
	step: { type: Object, required: true },
	index: { type: Number, required: true },
});
const emit = defineEmits(["update", "ready", "write"]);
const { form, p, patch, without, steps, sources } = useRoutineForm(props, emit);

const kind = computed(() => (props.step.step === "agent.task" ? "task" : "ask"));
const textKey = computed(() => (kind.value === "task" ? "task" : "question"));
const all = computed(() => form.lists.value?.agents || []);
const agents = computed(() => {
	const out = all.value
		.filter((a) => !a[kind.value])
		.map((a) => ({ value: a.name, label: a.label }));
	const now = all.value.find((a) => a.name === p.value.agent);
	if (p.value.agent && !out.some((o) => o.value === p.value.agent))
		out.push({
			value: p.value.agent,
			label: `${now ? now.label : "An agent"} (cannot be used now)`,
		});
	return out;
});
const refused = computed(() => all.value.filter((a) => a[kind.value]));

const before = computed(() => steps.value.slice(0, props.index));
const hasDrafts = computed(() => before.value.some((s) => s.step === "erp.create_draft"));
const texts = computed(() => {
	const out = [{ value: "none", label: "Nothing" }];
	before.value.forEach((s, i) => {
		const keys = s.step === "think.json" && !s.params.for_each ? answersOf(s) : [];
		if (s.step.startsWith("agent.")) keys.push("text");
		for (const k of keys)
			out.push({
				value: `${s.out}.${k}`,
				label: `${words(k)} from ${stepName(steps.value, i)}`,
			});
	});
	const now = p.value.body_from;
	if (now && !out.some((o) => o.value === now))
		out.push({ value: now, label: "From an earlier step" });
	return out;
});
const drop = (key) => emit("update", { ...props.step, params: without(key) });
const pickBody = (v) => (v === "none" ? drop("body_from") : patch({ body_from: v }));
// with no list there is nothing left to test
const pickInput = (v) =>
	v === "none"
		? emit("update", {
				...props.step,
				params: without("input_from", "only_when", "otherwise"),
		  })
		: patch({ input_from: v });
</script>
