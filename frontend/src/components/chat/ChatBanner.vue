<!--
  The one grey shell for every note above the reply box (chat errors redesign E3). No amber, blue
  or pink: the icon is the only colour. A red alert icon means the chat can't run right now (the
  reply box is greyed out); a grey info icon, or a spinner, is a heads-up. Buttons sit on the right,
  two words at most. role="alert" for the red one, role="status" for the rest; focus never moves.
  Which banner shows is decided in lib/chatBanner.js, so there is never more than one.
-->
<template>
	<div
		class="jv-chat-banner"
		:role="blocking ? 'alert' : 'status'"
		:data-blocking="blocking ? 'true' : 'false'"
	>
		<JvSpinner v-if="busy" :size="20" color="currentColor" />
		<FeatherIcon
			v-else
			:name="blocking ? 'alert-circle' : 'info'"
			class="jv-cb-icon"
			:class="{ 'jv-cb-icon--bad': blocking }"
			aria-hidden="true"
		/>
		<div class="jv-cb-body">
			<div class="jv-cb-title" data-cb-title>{{ title }}</div>
			<div v-if="message" class="jv-cb-msg">{{ message }}</div>
		</div>
		<div v-if="$slots.default" class="jv-cb-actions">
			<slot />
		</div>
	</div>
</template>

<script setup>
import { FeatherIcon } from "frappe-ui";
import JvSpinner from "@/components/JvSpinner.vue";

defineProps({
	// Red alert icon, and the reply box is disabled while this shows.
	blocking: { type: Boolean, default: false },
	title: { type: String, required: true },
	message: { type: String, default: "" },
	// A spinner instead of the icon: something is still finishing.
	busy: { type: Boolean, default: false },
});
</script>

<style scoped>
.jv-chat-banner {
	display: flex;
	align-items: flex-start;
	gap: 10px;
	margin-bottom: 10px;
	padding: 10px 12px;
	border: 1px solid var(--border-2);
	border-radius: 12px;
	background: var(--surface-1);
}
.jv-cb-icon {
	flex: none;
	width: 16px;
	height: 16px;
	margin-top: 2px;
	color: var(--text-3);
}
.jv-cb-icon--bad {
	color: var(--red);
}
.jv-cb-body {
	flex: 1;
	min-width: 0;
}
.jv-cb-title {
	font-size: 13.5px;
	font-weight: 600;
	line-height: 20px;
	color: var(--text);
}
.jv-cb-msg {
	font-size: 13px;
	line-height: 1.5;
	color: var(--text-2);
}
.jv-cb-actions {
	display: flex;
	flex: none;
	align-items: center;
	gap: 6px;
}
</style>
