<script setup>
// The safety confirm for a sensitive change (a card whose risk is "sensitive"): a red-tinted frame,
// a strip that says why it is different, the card body in the default slot, and one red button.
// The host owns the calls: Confirm and Cancel only emit.
import { Button } from "frappe-ui";

defineProps({
	busy: { type: Boolean, default: false },
	disabled: { type: Boolean, default: false },
	reason: { type: String, default: "" },
	hint: { type: String, default: "" },
});
defineEmits(["confirm", "cancel"]);
</script>

<template>
	<div class="sc-card" role="group" aria-label="Check this change before it runs">
		<div class="sc-strip">
			<svg
				class="sc-shield"
				width="15"
				height="15"
				viewBox="0 0 24 24"
				fill="none"
				stroke="currentColor"
				stroke-width="1.9"
				stroke-linecap="round"
				stroke-linejoin="round"
				aria-hidden="true"
			>
				<path d="M12 3 5 6v5c0 4.5 3 8.3 7 10 4-1.7 7-5.5 7-10V6l-7-3z" />
				<path d="M12 8v4M12 15.5v.01" />
			</svg>
			<span class="sc-title">Check this change before it runs</span>
			<slot name="meta" />
		</div>
		<div class="sc-body"><slot /></div>
		<div class="sc-foot">
			<Button
				theme="red"
				variant="solid"
				class="sc-confirm"
				:loading="busy"
				:disabled="disabled"
				:title="reason"
				@click="$emit('confirm')"
			>
				Confirm change
			</Button>
			<span v-if="hint" class="sc-hint">{{ hint }}</span>
			<Button variant="ghost" class="sc-cancel" :disabled="busy" @click="$emit('cancel')">
				Cancel
			</Button>
		</div>
	</div>
</template>

<style scoped>
.sc-card {
	border: 1px solid var(--red-border, #f3b4b4);
	background: var(--red-tint, #fff8f8);
	border-radius: 10px;
	overflow: hidden;
}
.sc-strip {
	display: flex;
	align-items: center;
	gap: 7px;
	padding: 8px 14px;
	background: var(--red-tint-strong, #fdeaea);
	color: var(--red-text, #b42318);
	font-size: 13px;
	font-weight: 600;
}
.sc-shield {
	flex: none;
}
.sc-title {
	flex: 1;
	min-width: 0;
}
.sc-body {
	padding: 10px 14px 4px;
}
.sc-foot {
	display: flex;
	align-items: center;
	gap: 10px;
	padding: 8px 14px 12px;
}
.sc-hint {
	margin-left: auto;
	font-size: 12px;
	color: var(--text-3, #6b7280);
}
.sc-hint + .sc-cancel {
	margin-left: 0;
}
.sc-cancel {
	margin-left: auto;
}
.sc-hint ~ .sc-cancel {
	margin-left: 0;
}
</style>
