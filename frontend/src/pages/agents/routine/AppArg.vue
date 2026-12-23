<template>
	<Select
		class="w-full"
		v-if="arg.kind === 'choice' || arg.kind === 'check'"
		:modelValue="modelValue == null ? undefined : String(modelValue)"
		:options="options"
		placeholder="Pick one"
		@update:modelValue="(v) => emit('update:modelValue', typed(v))"
	/>
	<TextInput
		v-else
		:type="arg.kind === 'number' ? 'number' : 'text'"
		:modelValue="modelValue == null ? '' : String(modelValue)"
		@update:modelValue="(v) => emit('update:modelValue', typed(v))"
	/>
</template>

<script setup>
// The fixed value of one argument of an app's action, in the kind the app asks for.
import { computed } from "vue";
import { Select, TextInput } from "frappe-ui";

const props = defineProps({
	arg: { type: Object, required: true },
	modelValue: { type: [String, Number, Boolean], default: undefined },
});
const emit = defineEmits(["update:modelValue"]);
const YES_NO = [
	{ value: "true", label: "Yes" },
	{ value: "false", label: "No" },
];
const options = computed(() =>
	props.arg.kind === "check"
		? YES_NO
		: (props.arg.options || []).map((o) => ({ value: String(o.value), label: o.label }))
);
function typed(v) {
	if (v === "" || v == null) return "";
	if (props.arg.kind === "check") return v === "true";
	if (props.arg.kind === "number") return Number(v);
	if (props.arg.kind === "choice")
		return props.arg.options.find((o) => String(o.value) === String(v))?.value ?? v;
	return v;
}
</script>
