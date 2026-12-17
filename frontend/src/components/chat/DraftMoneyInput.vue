<script setup>
// A money value in the draft form: at rest it reads "₹ 4,72,780.00" (Indian grouping for INR, the
// record's currency otherwise); while it is being edited it is a plain number. The model always holds
// the plain number string, so the save sends Number(value) as it did for a number input. `plain`
// draws a bare input (a grid cell) instead of a frappe-ui FormControl.
// Relative imports only (see draftFormImportGraph.spec.js).
import { computed, ref } from "vue";
import { FormControl } from "frappe-ui";
import { moneyAtRest, parseMoney } from "../../lib/draftFormat";

const props = defineProps({
	modelValue: { type: [String, Number], default: "" },
	currency: { type: String, default: "" },
	plain: { type: Boolean, default: false },
	ariaLabel: { type: String, default: "" },
	id: { type: String, default: "" },
	describedby: { type: String, default: "" },
	required: { type: Boolean, default: false },
});
const emit = defineEmits(["update:modelValue"]);
const focused = ref(false);
const text = computed(() =>
	focused.value ? String(props.modelValue ?? "") : moneyAtRest(props.modelValue, props.currency)
);
// While typing the box keeps what was typed; on blur the value is the parsed number.
const onInput = (v) => emit("update:modelValue", v);
const onBlur = (e) => {
	focused.value = false;
	emit("update:modelValue", parseMoney(e && e.target ? e.target.value : props.modelValue));
};
</script>

<template>
	<input
		v-if="plain"
		type="text"
		inputmode="decimal"
		class="jv-action-input jv-money"
		:id="id || undefined"
		:value="text"
		:aria-label="ariaLabel || undefined"
		:aria-describedby="describedby || undefined"
		:aria-required="required ? 'true' : undefined"
		autocomplete="off"
		@focus="focused = true"
		@input="onInput($event.target.value)"
		@blur="onBlur"
	/>
	<FormControl
		v-else
		type="text"
		variant="subtle"
		class="jv-fc jv-fc-num jv-money"
		inputmode="decimal"
		:model-value="text"
		:aria-label="ariaLabel || undefined"
		autocomplete="off"
		@focus="focused = true"
		@update:model-value="onInput"
		@blur="onBlur"
	/>
</template>

<style scoped>
.jv-money,
.jv-money :deep(input) {
	text-align: right;
}
</style>
