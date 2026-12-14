<template>
	<!-- frappe-ui's Combobox, not Autocomplete: Autocomplete's list did not take clicks inside
	     the Settings dialog, while Combobox is built on the same layers as the dialog. -->
	<Combobox
		trigger="button"
		class="w-full"
		:options="options"
		:model-value="selectedValue"
		portal-to="[role=dialog]"
		align="end"
		placeholder="Search country or code"
		empty-text="No country found"
		data-country-search
		@update:model-value="pick"
		@update:query="(q) => (query = q || '')"
	>
		<template #item-suffix="{ item }">
			<span class="text-sm text-ink-gray-5">{{ codes[item.value] }}</span>
		</template>
	</Combobox>
</template>

<script setup>
import { computed, ref } from "vue";
import { Combobox } from "frappe-ui";

const props = defineProps({
	// The country name, or "" for no default.
	modelValue: { type: String, default: "" },
	// [{ country, code }]
	countries: { type: Array, default: () => [] },
});
const emit = defineEmits(["update:modelValue"]);

const NONE = "none";
// The value holds the code too, because Combobox searches labels and values: "91" finds India.
const valueOf = (c) => `${c.country} +${c.code}`;

// Frappe lists a few territories without a dialling code; they cannot be a default.
const dialable = computed(() => props.countries.filter((c) => c.code));
const query = ref("");
// Names that start with the search come first, so "india" then Enter picks India,
// not British Indian Ocean Territory.
const options = computed(() => {
	const q = query.value.trim().toLowerCase();
	const first = (c) => (q && c.country.toLowerCase().startsWith(q) ? 0 : 1);
	const sorted = [...dialable.value].sort((a, b) => first(a) - first(b));
	return [
		{ label: "No default", value: NONE },
		...sorted.map((c) => ({ label: c.country, value: valueOf(c) })),
	];
});
const codes = computed(() =>
	Object.fromEntries(dialable.value.map((c) => [valueOf(c), `+${c.code}`]))
);

const selectedValue = computed(() => {
	const c = props.countries.find((x) => x.country === props.modelValue);
	return c ? valueOf(c) : NONE;
});

function pick(value) {
	if (!value) return;
	const c = props.countries.find((x) => valueOf(x) === value);
	emit("update:modelValue", c ? c.country : "");
}
</script>

<style>
/* The popover's search box has no border of its own, so the app-wide 1px focus
   outline (index.css) drew a square inside the popover. The open list and the
   text cursor already show where focus is. Not scoped: the popover is portaled. */
:root:root input[data-country-search]:focus-visible {
	outline: none;
}
</style>
