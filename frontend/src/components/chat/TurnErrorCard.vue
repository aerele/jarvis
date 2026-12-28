<!--
  The card under a failed reply: what failed, why, what to do and whose side it
  is on. Presentational only, like DeliveryStatus.vue: the parent decides which
  actions are offered and does them. `card` comes from turnErrorInfo
  (lib/errors.js); the raw stored error is never printed here.
-->
<template>
	<div role="alert" class="jv-errcard" :class="'jv-errcard--' + tone">
		<FeatherIcon
			:name="tone === 'wait' ? 'clock' : 'alert-triangle'"
			class="jv-errcard-icon"
			aria-hidden="true"
		/>
		<div class="jv-errcard-body">
			<Badge
				v-if="card.side?.label"
				class="jv-errcard-side"
				variant="outline"
				theme="gray"
				size="md"
				:label="card.side.label"
			/>
			<div class="jv-errcard-title">{{ card.title }}</div>
			<div v-if="card.reason" class="jv-errcard-reason">{{ card.reason }}</div>
			<div v-if="noChange" class="jv-errcard-reason">
				{{ __("No changes were made to your data.") }}
			</div>
			<div v-if="steps || statusUrl" class="jv-errcard-steps">
				{{ steps }}
				<a
					v-if="statusUrl"
					:href="statusUrl"
					target="_blank"
					rel="noopener noreferrer"
					class="jv-err-link"
					>{{ statusLabel }} <span aria-hidden="true">&#8599;</span></a
				>
			</div>
			<div v-if="card.passOn" class="jv-errcard-passon">
				<div class="jv-errcard-passon-head">
					<span>{{ __("Message for your admin") }}</span>
					<Button variant="ghost" size="sm" @click="copyPassOn">
						{{ copied ? __("Copied") : __("Copy") }}
					</Button>
				</div>
				<div ref="passOnEl" class="jv-errcard-passon-text">{{ card.passOn }}</div>
			</div>
			<div
				v-if="canReconnect || canAddModel || canRetry || canReport"
				class="jv-errcard-actions"
			>
				<Button
					v-if="canReconnect"
					data-action="reconnect"
					variant="solid"
					@click="emit('reconnect')"
				>
					{{ reconnectLabel }}
				</Button>
				<Button
					v-if="canAddModel"
					data-action="add-model"
					:variant="canReconnect ? 'outline' : 'solid'"
					@click="emit('add-model')"
				>
					{{ __("Add a backup model") }}
				</Button>
				<Button
					v-if="canRetry"
					data-action="retry"
					:variant="canReconnect || canAddModel ? 'outline' : 'solid'"
					:disabled="retrying"
					@click="emit('retry')"
				>
					{{ retrying ? __("Retrying…") : retryLabel }}
				</Button>
				<Button
					v-if="canReport"
					data-action="report"
					variant="outline"
					:disabled="reportDisabled"
					@click="emit('report')"
				>
					{{ __("Report error") }}
				</Button>
			</div>
			<div v-if="showRef" class="jv-errcard-foot">
				<span v-if="runRef" class="jv-errcard-ref">{{ __("Ref") }} {{ runRef }}</span>
				<span v-if="runRef && models" aria-hidden="true"> · </span>
				<span v-if="models">{{ models }}</span>
			</div>
		</div>
	</div>
</template>

<script setup>
import { computed, onBeforeUnmount, ref } from "vue";
import { Badge, Button, FeatherIcon } from "frappe-ui";
import { copyText } from "@/lib/actionSummary.js";
import { __ } from "@/lib/i18n";

const props = defineProps({
	card: { type: Object, required: true },
	noChange: { type: Boolean, default: false },
	statusUrl: { type: String, default: "" },
	statusLabel: { type: String, default: "" },
	canRetry: { type: Boolean, default: false },
	retryLabel: { type: String, default: "" },
	retrying: { type: Boolean, default: false },
	canReconnect: { type: Boolean, default: false },
	reconnectLabel: { type: String, default: "" },
	canAddModel: { type: Boolean, default: false },
	canReport: { type: Boolean, default: false },
	reportDisabled: { type: Boolean, default: false },
	runRef: { type: String, default: "" },
});
const emit = defineEmits(["retry", "reconnect", "add-model", "report"]);

const tone = computed(() => (props.card.tone === "wait" ? "wait" : "fix"));
const models = computed(() => (props.card.models || []).join(", "));
// The reference is for support, so it shows only where the user is sent to support: a fault on
// our side. On a provider's or the ERP's side it is one more line the user cannot use.
const showRef = computed(
	() => props.card.side?.key === "jarvis" && !!(props.runRef || models.value)
);

// With the "Add a backup model" button on the card, a step that names the button, or a
// "Try again after <time>" whose time the reason already gives, says the same thing twice.
const steps = computed(() => {
	const all = props.card.steps || [];
	if (!props.canAddModel) return all.join(" ");
	const reason = props.card.reason || "";
	return all
		.filter((step) => {
			if (/\bbackup model\b/i.test(step)) return false;
			const time = /^Try again after (.+)\.$/.exec(step)?.[1];
			return !(time && reason.includes(time));
		})
		.join(" ");
});

const passOnEl = ref(null);
const copied = ref(false);
let copiedTimer = null;
onBeforeUnmount(() => clearTimeout(copiedTimer));

async function copyPassOn() {
	if (!(await copyText(props.card.passOn)) && !copySelected()) return;
	copied.value = true;
	clearTimeout(copiedTimer);
	copiedTimer = setTimeout(() => (copied.value = false), 2000);
}

// A plain http page has no clipboard API: copy the message from a selection. If
// that fails too, the text stays selected for a manual copy.
function copySelected() {
	const range = document.createRange();
	range.selectNodeContents(passOnEl.value);
	const selection = window.getSelection();
	selection.removeAllRanges();
	selection.addRange(range);
	return !!document.execCommand?.("copy");
}
</script>

<style scoped>
.jv-errcard {
	--jv-errcard-tone: var(--red);
	--jv-errcard-fill: var(--red-bg);
	--jv-errcard-edge: var(--red-bd);
	display: flex;
	align-items: flex-start;
	gap: 8px;
	box-sizing: border-box;
	width: 100%;
	max-width: 679px;
	padding: 16px;
	border: 1px solid var(--jv-errcard-edge);
	border-radius: 11px;
	background: var(--jv-errcard-fill);
}
.jv-errcard--wait {
	--jv-errcard-tone: var(--amber);
	--jv-errcard-fill: var(--amber-bg);
	--jv-errcard-edge: var(--amber-bd);
}
.jv-errcard-icon {
	flex: none;
	width: 20px;
	height: 20px;
	color: var(--jv-errcard-tone);
}
.jv-errcard-body {
	flex: 1;
	min-width: 0;
	display: flex;
	flex-direction: column;
	align-items: flex-start;
	gap: 8px;
	overflow-wrap: anywhere;
}
.jv-errcard-side {
	max-width: 100%;
	font-size: 12px;
}
.jv-errcard-title {
	font-size: 16px;
	line-height: 24px;
	font-weight: 600;
	color: var(--text);
}
.jv-errcard-reason {
	font-size: 13px;
	line-height: 21px;
	color: var(--text);
}
.jv-errcard-steps {
	font-size: 13px;
	line-height: 21px;
	color: var(--text-2);
}
.jv-errcard-passon {
	align-self: stretch;
	padding: 8px 16px;
	border: 1px solid var(--jv-errcard-edge);
	border-radius: 8px;
	background: var(--surface);
}
.jv-errcard-passon-head {
	display: flex;
	align-items: center;
	justify-content: space-between;
	gap: 8px;
	font-size: 12px;
	font-weight: 600;
	color: var(--text-2);
}
.jv-errcard-passon-text {
	font-size: 13px;
	line-height: 21px;
	color: var(--text);
}
.jv-errcard-actions {
	display: flex;
	flex-wrap: wrap;
	gap: 8px;
}
.jv-errcard-foot {
	font-size: 12px;
	color: var(--text-3);
}
.jv-errcard-ref {
	font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
}
.jv-err-link {
	color: inherit;
	text-decoration: underline;
	text-underline-offset: 2px;
}
</style>
