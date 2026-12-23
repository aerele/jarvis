<template>
	<Combobox
		class="w-full"
		:options="options"
		:loading="search.loading.value"
		:modelValue="modelValue || null"
		:placeholder="placeholder"
		open-on-focus
		open-on-click
		@focus="(e) => (search.prime(), e?.target?.select?.())"
		@update:query="search.onQuery"
		@update:modelValue="(v) => v && emit('update:modelValue', String(v))"
	/>
</template>

<script setup>
// One record of a type by search; with no doctype it picks the record type itself.
import { computed, onBeforeUnmount } from "vue";
import { Combobox } from "frappe-ui";
import { searchLink } from "@/api";
import { useLinkSearch } from "@/composables/useLinkSearch";

const props = defineProps({
	modelValue: { type: String, default: "" },
	doctype: { type: String, default: "DocType" },
	placeholder: { type: String, default: "Pick a record type" },
});
const emit = defineEmits(["update:modelValue"]);
const search = useLinkSearch((q) => searchLink(props.doctype, q, 20), {
	mapper: (rows) => (rows || []).map((x) => ({ label: x.value, value: x.value })),
});
const options = computed(() => {
	const rows = search.options.value;
	const v = props.modelValue;
	return v && !rows.some((r) => r.value === v) ? [{ label: v, value: v }, ...rows] : rows;
});
onBeforeUnmount(() => search.cleanup());
</script>
