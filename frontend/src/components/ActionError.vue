<!--
  Rich, actionable failure for a chat ACTION card (confirm a gated tool, apply a
  model-drafted create/update). Replaces the old flat red `.jv-draft-error` box:
  a clear headline, the message, a visible "what you can do" hint, and the real
  reason tucked behind a "Show details" expander - mirroring the turn-level error
  card. Fed by the enriched `{ok:false, error:{code, message, detail, hint}}`
  envelope (see jarvis/api.py _translate_write_error); tolerates a bare string or
  a partial object so the thrown-error (network/500) fallback still renders. A
  failed confirmation also shows its reference (error.reference) for support.
-->
<template>
	<div role="alert">
		<Banner type="error" :title="headline" :message="err.message">
			<div v-if="hint" class="jv-ae-hint">{{ hint }}</div>
			<details v-if="err.detail" class="jv-ae-details">
				<summary>Show details</summary>
				<div class="jv-ae-detail">{{ err.detail }}</div>
			</details>
			<FailureReference :id="reference" />
			<div v-if="reportable" class="jv-ae-report">
				<Button size="sm" variant="subtle" @click="emit('report', { reference })">
					Report error
				</Button>
			</div>
		</Banner>
	</div>
</template>

<script setup>
import { computed } from "vue";
import { Button } from "frappe-ui";
import { failureReferenceOf, personError } from "@/lib/actionSummary";
import Banner from "./Banner.vue";
import FailureReference from "./FailureReference.vue";

const props = defineProps({
	// The envelope's `error` object, or a plain message string (fallback path).
	error: { type: [Object, String], default: () => ({}) },
	// The host can open a support ticket (Report error). Only an internal failure gets the action.
	canReport: { type: Boolean, default: false },
});
const emit = defineEmits(["report"]);

// Plain-language headline keyed by the wire `code`. This is the ACTION-failure
// axis - distinct from ChatView's run/transport taxonomy (lib/errors.js
// turnErrorInfo, formerly ChatView's own ERROR_HEADLINES before #702), kept
// separate on purpose.
const HEADLINES = {
	PermissionDeniedError: "This action is not allowed",
	InvalidArgumentError: "A value was not accepted",
	ValidationError: "A value was not accepted",
	NoDataError: "No records matched",
	ResultTooLargeError: "That result is too large",
	ToolNotFoundError: "That action is not available",
	ServerRestarting: "The server is restarting",
	ServerUnreadable: "The server's reply could not be read",
};

// The next step for a refusal the server sent no hint with.
const STEPS = {
	PermissionDeniedError: "Ask your workspace admin for access.",
	InvalidArgumentError: "Change the value named above, then try again.",
	ValidationError: "Change the value named above, then try again.",
	NoDataError: "Check the filter or date range in your request, then ask again.",
	ResultTooLargeError: "Ask for a smaller date range, fewer fields or an export.",
	ToolNotFoundError: "Ask to do it another way, or ask your workspace admin to check your ERP.",
};

// The person's words when a refusal carries them (error.person_message).
const err = computed(() => personError(props.error));

// Internal = nobody on the workspace can fix it: the bench's InternalError, or a 5xx.
const internal = computed(
	() => err.value.code === "InternalError" || Number(err.value.status) >= 500
);
// A code with no headline of its own still says whose fault it is (#125): the server
// crashed, or it refused the action for the reason in the message below.
const headline = computed(
	() =>
		HEADLINES[err.value.code] ||
		(internal.value ? "The server crashed during this action" : "This action was refused")
);
const reportable = computed(() => props.canReport && internal.value);
const hint = computed(
	() =>
		err.value.hint ||
		STEPS[err.value.code] ||
		(reportable.value
			? "Check your records before you repeat it. If it fails again, report it to support."
			: "")
);
// A failed confirmation's own id, for support (absent on a draft-panel failure).
const reference = computed(() => failureReferenceOf(err.value));
</script>

<style scoped>
.jv-ae-hint {
	font-size: 12.5px;
	color: var(--text-2);
	line-height: 1.5;
	margin-top: 6px;
}
.jv-ae-details {
	margin-top: 6px;
}
.jv-ae-report {
	margin-top: 8px;
}
.jv-ae-details summary {
	font-size: 11.5px;
	color: var(--text-3);
	cursor: pointer;
}
.jv-ae-detail {
	font-size: 12px;
	color: var(--text-2);
	line-height: 1.5;
	margin-top: 4px;
	white-space: pre-wrap;
	overflow-wrap: anywhere;
}
</style>
