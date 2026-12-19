<!--
  The failed-reply notice in the thread (chat errors redesign E1). No pink card: a red alert icon,
  a plain title, a grey hint, then the buttons. The raw reason, model names and codes fold under
  "Show details" and never show up front. Presentational only: ChatView owns retry, the support
  draft and the settings pane, and decides who may see which button.

  Buttons are two words at most. Admin-fixable failures put the admin's step ("Check models",
  "Reconnect") first as the solid button and "Try again" turns subtle. After three failed tries in
  a row the title becomes "This keeps failing" and "Report issue" appears.
-->
<template>
	<div class="jv-reply-error" role="alert" data-reply-error>
		<FeatherIcon name="alert-circle" class="jv-re-icon" aria-hidden="true" />
		<div class="jv-re-body">
			<div class="jv-re-title" data-re-title>{{ title }}</div>
			<div v-if="info.noChange" class="jv-re-hint">No changes were made to your data.</div>
			<div v-if="hint || info.statusUrl" class="jv-re-hint" data-re-hint>
				{{ hint }}
				<a
					v-if="info.statusUrl"
					:href="info.statusUrl"
					target="_blank"
					rel="noopener noreferrer"
					class="jv-re-link"
					>{{ info.statusLabel }} <span aria-hidden="true">&#8599;</span></a
				>
			</div>
			<div v-if="showButtons || rows.length" class="jv-re-actions">
				<Button
					v-if="hasAction"
					size="sm"
					variant="solid"
					data-act="action"
					@click="
						emit(
							info.action === 'models' ? 'check-models' : 'reconnect',
							info.upstream
						)
					"
					>{{ info.actionLabel }}</Button
				>
				<Button
					v-if="canRetry"
					size="sm"
					:variant="hasAction ? 'subtle' : 'solid'"
					:disabled="busy"
					data-act="retry"
					@click="emit('retry')"
				>
					<template #prefix><FeatherIcon name="rotate-cw" class="size-3.5" /></template>
					{{ busy ? "Retrying…" : retryLabel }}
				</Button>
				<Button
					v-if="canReport"
					size="sm"
					variant="subtle"
					:disabled="reportBusy"
					data-act="report"
					@click="emit('report')"
					>Report issue</Button
				>
				<Button
					v-if="rows.length"
					size="sm"
					variant="ghost"
					:aria-expanded="open ? 'true' : 'false'"
					data-act="details"
					@click="open = !open"
					>{{ open ? "Hide details" : "Show details" }}</Button
				>
			</div>
			<dl v-if="open && rows.length" class="jv-re-details" data-re-details>
				<template v-for="(row, i) in rows" :key="i">
					<dt>{{ row.label }}</dt>
					<dd>{{ row.value }}</dd>
				</template>
			</dl>
		</div>
	</div>
</template>

<script setup>
import { computed, ref } from "vue";
import { Button, FeatherIcon } from "frappe-ui";

// After this many failed tries in a row the card stops offering the same thing again.
const KEEPS_FAILING_AT = 3;

const props = defineProps({
	// turnErrorInfo(...) for this reply: headline, hint, models, action, actionLabel, noChange, ...
	info: { type: Object, required: true },
	// The stored error text and the model that failed: details only.
	raw: { type: String, default: "" },
	model: { type: String, default: "" },
	// "Try again" is allowed (retryable, latest reply, current thread).
	canRetry: { type: Boolean, default: false },
	retryLabel: { type: String, default: "Try again" },
	busy: { type: Boolean, default: false },
	// The thread is current, so the admin action may run.
	showActions: { type: Boolean, default: true },
	// Only a workspace admin gets "Check models" / "Reconnect"; a member gets the hint.
	admin: { type: Boolean, default: false },
	// Consecutive failed replies for this message, this one included.
	failStreak: { type: Number, default: 1 },
	canReport: { type: Boolean, default: false },
	reportBusy: { type: Boolean, default: false },
});
const emit = defineEmits(["retry", "check-models", "reconnect", "report"]);

const open = ref(false);
const keepsFailing = computed(() => props.failStreak >= KEEPS_FAILING_AT);
const title = computed(() => (keepsFailing.value ? "This keeps failing" : props.info.headline));
const hint = computed(() =>
	keepsFailing.value
		? `It failed ${props.failStreak} times. Tell us and we'll look into it.`
		: props.info.hint
);
const hasAction = computed(() => !!props.info.action && props.showActions && props.admin);
const showButtons = computed(() => props.canRetry || props.canReport || hasAction.value);
// label | value pairs: one per model that failed, else the stored reason and the model.
const rows = computed(() => {
	const out = [];
	for (const m of props.info.models || []) {
		out.push({ label: m.model, value: [m.reason, m.next].filter(Boolean).join(". ") });
	}
	if (!out.length && props.model) out.push({ label: "Model", value: props.model });
	if (props.raw) out.push({ label: "Reason", value: props.raw });
	return out;
});
</script>

<style scoped>
.jv-reply-error {
	display: flex;
	align-items: flex-start;
	gap: 10px;
	padding: 4px 0;
}
.jv-re-icon {
	flex: none;
	width: 16px;
	height: 16px;
	margin-top: 2px;
	color: var(--red);
}
.jv-re-body {
	flex: 1;
	min-width: 0;
}
.jv-re-title {
	font-size: 14px;
	font-weight: 600;
	line-height: 20px;
	color: var(--text);
}
.jv-re-hint {
	margin-top: 2px;
	font-size: 13px;
	line-height: 1.5;
	color: var(--text-2);
}
.jv-re-link {
	color: var(--text-2);
	text-decoration: underline;
	text-underline-offset: 2px;
}
.jv-re-actions {
	display: flex;
	flex-wrap: wrap;
	align-items: center;
	gap: 6px;
	margin-top: 8px;
}
.jv-re-details {
	display: grid;
	grid-template-columns: max-content 1fr;
	gap: 4px 12px;
	margin: 8px 0 0;
	padding: 8px 10px;
	max-height: 160px;
	overflow: auto;
	border-radius: 8px;
	background: var(--surface-2);
	font-size: 12px;
	line-height: 1.5;
	color: var(--text-2);
}
.jv-re-details dt {
	font-weight: 600;
}
.jv-re-details dd {
	margin: 0;
	white-space: pre-wrap;
	overflow-wrap: anywhere;
}
</style>
