<template>
	<div class="pcal2-orow pcal2-adjrow">
		<div class="pcal2-nm">
			{{ __("Adjustments") }}
			<small>{{ subtitle }}</small>
		</div>
		<div class="pcal2-amt">{{ format.money(figures?.amount) }}</div>
		<button
			type="button"
			class="pcal2-viewbtn"
			:disabled="!canView"
			:aria-label="__('View {0} adjustments', [sideTitle(side)])"
			@click="$emit('open-list', request, $event.currentTarget)"
		>
			{{ __("View") }}
		</button>
	</div>
</template>

<script setup>
import { computed } from "vue";
import { __ } from "@/lib/i18n";
import { canOpenList, sideTitle } from "./figures";

const props = defineProps({ side: String, figures: Object, overview: Object, format: Object });
defineEmits(["open-list"]);

const request = computed(() => ({ kind: "adjustments", side: props.side }));
const canView = computed(
	() => props.figures?.count > 0 && canOpenList(request.value, props.overview)
);
const subtitle = computed(() => {
	if (!canOpenList(request.value, props.overview)) return __("Hidden for your role");
	const label = __("Advances, unallocated payments and return invoices");
	const count = props.figures?.count;
	if (count == null) return label;
	const number = props.format.count(count);
	return __("{0} · {1}", [
		label,
		count === 1 ? __("{0} item", [number]) : __("{0} items", [number]),
	]);
});
</script>
