<script setup>
// The one shell of every confirmation in the chat that is neither a draft card nor a sensitive
// change: the DraftCard look (grey header band with the action as its title and a gray
// "Waiting for you" Badge, white body, buttons left and hint right). The words come from
// approvalViewOf (lib/approvalCardView.js). The host owns the calls: the buttons only emit.
// A card that carries its own buttons in the body (pay, sign in) sets `bodyOnly`.
import { Badge, Button } from "frappe-ui";

defineProps({
	view: { type: Object, required: true },
	// "" | "confirm" | "approveAll": which button shows the spinner
	busyKind: { type: String, default: "" },
	busy: { type: Boolean, default: false },
	disabled: { type: Boolean, default: false },
	reason: { type: String, default: "" },
	hint: { type: String, default: "" },
	bodyOnly: { type: Boolean, default: false },
});
defineEmits(["confirm", "approve-all", "cancel"]);
</script>

<template>
	<section class="ap" role="group" :aria-label="view.title" data-approval-card>
		<header class="ap-head">
			<h3 class="ap-title">{{ view.title }}</h3>
			<Badge theme="gray" variant="subtle" label="Waiting for you" />
			<slot name="meta" />
		</header>
		<p v-if="view.note" class="ap-note" data-approval-note>{{ view.note }}</p>
		<div class="ap-body"><slot /></div>
		<p v-if="view.runNote" class="ap-note ap-runnote" data-approval-runnote>
			{{ view.runNote }}
		</p>
		<div v-if="!bodyOnly" class="ap-foot">
			<Button
				:variant="'solid'"
				:theme="view.danger ? 'red' : 'gray'"
				:label="busy && busyKind !== 'approveAll' ? view.phases.working : view.primary"
				:loading="busy && busyKind !== 'approveAll'"
				:disabled="disabled || busy"
				:title="reason"
				data-approval-primary
				@click="$emit('confirm')"
			/>
			<Button
				v-if="view.approveAll"
				variant="subtle"
				:label="view.approveAll"
				:loading="busy && busyKind === 'approveAll'"
				:disabled="disabled || busy"
				:title="reason"
				data-approval-all
				@click="$emit('approve-all')"
			/>
			<Button
				variant="ghost"
				:label="view.ghost || view.cancel"
				:disabled="busy"
				data-approval-cancel
				@click="$emit('cancel')"
			/>
			<span v-if="busy" class="ap-hint" data-approval-locked
				>Buttons lock until it finishes</span
			>
			<span v-else-if="hint" class="ap-hint">{{ hint }}</span>
		</div>
	</section>
</template>

<style scoped>
.ap {
	margin-top: 12px;
	border: 1px solid var(--border-2, #e2e2e6);
	border-radius: 12px;
	background: var(--surface, #fff);
	color: var(--text, #171717);
	font-size: 14px;
	line-height: 1.45;
	overflow: hidden;
	min-width: 0;
	max-width: 100%;
}
.ap-head {
	display: flex;
	align-items: center;
	gap: 8px;
	padding: 10px 14px;
	background: color-mix(in srgb, var(--surface-2, #f1f1f3) 50%, var(--surface, #fff));
	border-bottom: 1px solid var(--border-2, #e2e2e6);
}
.ap-title {
	margin: 0;
	font-size: 15px;
	font-weight: 600;
	min-width: 0;
	overflow-wrap: anywhere;
}
.ap-note {
	margin: 0;
	padding: 10px 14px 0;
	font-size: 13px;
	color: var(--text-2, #4a4a4f);
}
.ap-runnote {
	padding-bottom: 2px;
}
.ap-body {
	padding: 10px 14px 4px;
	min-width: 0;
}
.ap-foot {
	display: flex;
	flex-wrap: wrap;
	align-items: center;
	gap: 8px;
	padding: 8px 14px 12px;
}
.ap-hint {
	margin-left: auto;
	font-size: 12.5px;
	color: var(--text-2, #4a4a4f);
}
/* The body is the existing PendingCard: its own title is the header now, its rows read as
   label | value (12px grey label, 14px value) and an email body sits in a grey inset box. */
.ap-body :deep(.jv-pcard-head) {
	display: none;
}
.ap-body :deep(.jv-pcard-kv) {
	display: grid;
	grid-template-columns: 120px minmax(0, 1fr);
	justify-content: stretch;
	gap: 12px;
	padding: 3px 0;
}
.ap-body :deep(.jv-pcard-kv > span) {
	font-size: 12px;
	color: var(--text-2, #4a4a4f);
}
.ap-body :deep(.jv-pcard-kv > b) {
	font-size: 14px;
	font-weight: 400;
	text-align: left;
}
/* An update's old and new value sit in the value column like every other row: old grey and struck
   through, then the new one in the text colour (green is for success only). */
.ap-body :deep(.jv-pcard-diffrow) {
	grid-template-columns: 120px minmax(0, 1fr);
	gap: 12px;
	padding: 3px 0;
}
.ap-body :deep(.jv-pcard-vals) {
	display: block;
	text-align: left;
}
.ap-body :deep(.jv-pcard-lbl) {
	font-size: 12px;
	color: var(--text-2, #4a4a4f);
}
.ap-body :deep(.jv-pcard-arrow) {
	margin: 0 4px;
}
.ap-body :deep(.jv-pcard-from) {
	color: var(--text-3, #7e7e8a);
}
.ap-body :deep(.jv-pcard-to) {
	color: var(--text, #171717);
	font-weight: 400;
}
/* No monospace on an approval card: record names, diffs and origins read in the card's own font. */
.ap-body :deep(.font-mono),
.ap-body :deep(.jv-rec-id),
.ap-body :deep(.jv-pcard-ldiff),
.ap-body :deep(.jv-pcard-details pre),
.ap-body :deep(pre) {
	font-family: inherit;
}
.ap-body :deep(.jv-rec-id),
.ap-body :deep(.jv-rec-title) {
	font-size: 14px;
}
.ap-body :deep(pre.jv-pcard-body) {
	font-family: inherit;
	font-size: 14px;
	line-height: 1.45;
	background: var(--surface-2, #f1f1f3);
	border-radius: 8px;
	padding: 10px 12px;
}
</style>
