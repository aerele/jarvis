<template>
	<FormRow label="Report">
		<Combobox
			class="w-full"
			data-report
			:options="reports"
			:loading="search.loading.value || picking"
			:modelValue="p.report || null"
			placeholder="Pick a report"
			emptyText="No report matches"
			open-on-focus
			open-on-click
			@focus="(e) => (search.prime(), e?.target?.select?.())"
			@update:query="search.onQuery"
			@update:modelValue="(v) => v && pick(String(v))"
		/>
		<p v-if="error" class="mt-1.5 text-p-sm text-ink-red-4">{{ error }}</p>
	</FormRow>
	<template v-if="p.report && settings">
		<FormRow
			v-if="settings.filters.length || Object.keys(p.filters || {}).length"
			label="Filters"
		>
			<ReportFilters
				:key="p.report"
				:modelValue="p.filters || {}"
				:filters="settings.filters"
				@update:modelValue="(filters) => patch({ filters })"
			/>
		</FormRow>
		<FormRow label="Columns to read">
			<FieldChips
				:modelValue="p.fields || []"
				:options="columnOptions"
				placeholder="Add a column"
				:bare="!columnOptions.length"
				@update:modelValue="(fields) => patch({ fields })"
			/>
			<TextInput
				v-if="columns?.problem"
				class="mt-2"
				data-column-names
				placeholder="Or type the column names, with a comma between them"
				:modelValue="(p.fields || []).join(', ')"
				@change="(e) => patch({ fields: names(e.target.value) })"
			/>
			<div
				v-if="note || button"
				class="flex flex-col items-start gap-2"
				:class="
					(p.fields || []).length || columnOptions.length || columns?.problem
						? 'mt-2'
						: ''
				"
				data-columns-note
			>
				<p
					v-if="note"
					class="text-p-sm"
					:class="columns?.problem ? 'text-ink-red-4' : 'text-ink-gray-6'"
				>
					{{ note }}
				</p>
				<Button v-if="button" :label="button" @click="read" />
			</div>
		</FormRow>
		<div v-if="(p.fields || []).length" class="flex gap-4">
			<FormRow class="min-w-0 flex-[2.618]" label="Order by">
				<Select
					class="w-full"
					data-order
					:modelValue="order"
					:options="orders"
					@update:modelValue="setOrder"
				/>
			</FormRow>
			<FormRow class="min-w-0 flex-1" label="Lines to show">
				<TextInput
					type="number"
					min="1"
					max="50"
					:modelValue="p.limit ?? 50"
					@update:modelValue="
						(v) => patch({ limit: Math.min(50, Math.max(1, parseInt(v, 10) || 1)) })
					"
				/>
			</FormRow>
		</div>
		<p v-if="(p.fields || []).length" class="text-p-sm text-ink-gray-6">
			{{
				settings.total
					? "ERPNext adds up every line. The number of lines does not change the totals."
					: "This report has no total line. Later steps get only these lines, at most 50."
			}}
		</p>
	</template>
	<p v-else-if="p.report && !error" class="text-p-sm text-ink-gray-6">Loading…</p>
</template>

<script setup>
// Run a report: which one, its filters, and the columns the next steps get. A report shows its
// columns only after it ran, so the page runs it once when its filters are filled.
import { computed, onBeforeUnmount, ref, watch } from "vue";
import { Button, Combobox, Select, TextInput } from "frappe-ui";
import FieldChips from "./FieldChips.vue";
import FormRow from "./FormRow.vue";
import ReportFilters from "./ReportFilters.vue";
import { useLinkSearch } from "@/composables/useLinkSearch";
import { answerKey, missingFilters, orderChoices } from "@/lib/routineBuilder";
import { reportBlank } from "@/lib/routineBlanks";
import { useRoutineForm } from "./useRoutineForm";

const props = defineProps({
	step: { type: Object, required: true },
	index: { type: Number, required: true },
});
const emit = defineEmits(["update", "ready", "write"]);
const { form, p, patch, without } = useRoutineForm(props, emit);
const TYPING = 600; // wait for the end of a typed filter before the report runs again

const search = useLinkSearch((q) => form.reports.search(q), {
	mapper: (rows) =>
		(rows || []).map((r) => ({ label: r.name, value: r.name, description: r.about })),
});
const reports = computed(() => {
	const rows = search.options.value;
	const now = p.value.report;
	return now && !rows.some((r) => r.value === now)
		? [{ label: now, value: now }, ...rows]
		: rows;
});
const picking = ref(false);
const pickError = ref("");
const entry = computed(() => form.reports.settings(p.value.report));
const settings = computed(() => entry.value?.data);
const error = computed(() => pickError.value || entry.value?.error || "");

// The report and its first filters come in together, in one change.
async function pick(report) {
	if (report === p.value.report || picking.value) return;
	picking.value = true;
	pickError.value = "";
	const found = await form.reports.load(report);
	picking.value = false;
	if (!found.data) return (pickError.value = found.error);
	const filters = Object.fromEntries(
		found.data.filters.filter((f) => f.start != null).map((f) => [f.fieldname, f.start])
	);
	emit("update", {
		...props.step,
		params: { ...without("order_by"), report, filters, fields: [] },
	});
}

const columns = computed(() => form.reports.columns(p.value.report));
const list = computed(() => columns.value?.data || []);
const columnOptions = computed(() =>
	list.value.map((c) => ({ value: c.fieldname, label: c.label }))
);
const asked = computed(() => JSON.stringify(p.value.filters || {}));
const filled = computed(
	() =>
		!!settings.value &&
		!reportBlank(p.value) &&
		!missingFilters(p.value.filters || {}, settings.value.filters).length
);
const read = () => form.reports.run(p.value.report, p.value.filters || {});
const note = computed(() => {
	const c = columns.value;
	if (c?.loading) return "Running the report once to read its columns…";
	if (c?.problem) return c.problem;
	if (c?.data) return c.data.length ? "" : "This report gave no columns with these filters.";
	if (!filled.value) return "Fill in the filters first. Then you can pick the columns.";
	return settings.value.slow
		? "This is a slow report. Reading its columns can take a minute or two."
		: "";
});
const button = computed(() => {
	const c = columns.value;
	if (c?.loading || !filled.value) return "";
	if (c?.problem) return "Try again";
	if (c?.data) return c.asked === asked.value ? "" : "Read the columns again";
	return settings.value.slow ? "Read the columns" : "";
});
// By itself only the first time, and after a filter changed when the report could not run.
let timer = null;
watch(
	[filled, asked, () => p.value.report],
	(now, old) => {
		clearTimeout(timer);
		const c = columns.value;
		if (!filled.value || settings.value.slow || c?.loading || c?.data) return;
		if (c?.asked === asked.value) return;
		if (old.length && old[0] && old[2] === now[2]) timer = setTimeout(read, TYPING);
		else read();
	},
	{ immediate: true }
);
onBeforeUnmount(() => {
	clearTimeout(timer);
	search.cleanup();
});

// the names as the report has them, for a report the page cannot run
const names = (text) => [
	...new Set(
		text
			.split(",")
			.map((x) => (/^[A-Za-z_]\w*$/.test(x.trim()) ? x.trim() : answerKey(x)))
			.filter(Boolean)
	),
];

const orders = computed(() => orderChoices(p.value.fields || [], list.value, p.value.order_by));
const order = computed(() => {
	const [field, way] = String(p.value.order_by || "").split(" ");
	return field ? `${field} ${(way || "asc").toLowerCase()}` : "none";
});
const setOrder = (v) =>
	v === "none"
		? emit("update", { ...props.step, params: without("order_by") })
		: patch({ order_by: v });
</script>
