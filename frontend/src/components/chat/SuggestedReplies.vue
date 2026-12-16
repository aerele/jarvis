<!--
  The user's likely next messages under the latest reply (jarvis.chat.suggest_replies),
  after Frappe Flow's suggested replies. One tap sends that chip's text at once; the chat
  removes the chips after a send. Plain pill buttons: on hover or keyboard focus the border
  and fill firm up and a small up-arrow shows after the text. They fade in on arrival
  (opacity and blur, no slide; none under reduced motion). Shared by the desktop chat and
  the PWA (through @shared): the colours fall back from the desktop palette (theme.js) to
  the PWA's (pwa/src/index.css).
-->
<template>
	<div class="jv-followup-wrap">
		<div class="jv-followups" role="group" aria-label="Suggested replies">
			<button
				v-for="reply in replies"
				:key="reply"
				type="button"
				class="jv-followup"
				:title="reply"
				:aria-label="'Send: ' + reply"
				:disabled="disabled"
				@click="tap(reply)"
			>
				<span class="jv-followup-text">{{ reply }}</span>
				<svg
					class="jv-followup-arrow"
					width="13"
					height="13"
					viewBox="0 0 24 24"
					fill="none"
					stroke="currentColor"
					stroke-width="2.2"
					stroke-linecap="round"
					stroke-linejoin="round"
					aria-hidden="true"
				>
					<path d="M12 19V5" />
					<path d="m5 12 7-7 7 7" />
				</svg>
			</button>
		</div>
	</div>
</template>

<script setup>
const props = defineProps({
	replies: { type: Array, required: true },
	disabled: { type: Boolean, default: false },
});
// send: the tapped chip's text.
const emit = defineEmits(["send"]);

// On a touch screen they come up as the run ends, under a finger that may be going
// elsewhere: a tap in their first moment does nothing (as Flow does).
const shownAt = Date.now();
const coarse =
	typeof window !== "undefined" && !!window.matchMedia?.("(pointer: coarse)")?.matches;
function tap(reply) {
	if (props.disabled || (coarse && Date.now() - shownAt < 400)) return;
	emit("send", reply);
}
</script>

<style scoped>
.jv-followup-wrap {
	display: flex;
	flex-wrap: wrap;
	align-items: center;
	gap: 8px;
	margin-top: 10px;
	animation: jv-followup-in 0.6s cubic-bezier(0.2, 0.6, 0.2, 1);
}
@keyframes jv-followup-in {
	from {
		opacity: 0;
		filter: blur(4px);
	}
	to {
		opacity: 1;
		filter: blur(0);
	}
}
@media (prefers-reduced-motion: reduce) {
	.jv-followup-wrap {
		animation: none;
	}
}
.jv-followups {
	display: flex;
	flex-wrap: wrap;
	gap: 8px;
	max-width: 100%;
}
.jv-followup {
	display: inline-flex;
	align-items: center;
	gap: 7px;
	max-width: 100%;
	padding: 7px 12px;
	background: var(--surface, var(--card));
	border: 1px solid var(--border);
	border-radius: 999px;
	font-family: inherit;
	font-size: 13px;
	line-height: 1.35;
	text-align: left;
	color: var(--text-2, var(--ink7));
	cursor: pointer;
	transition: border-color 0.12s, background 0.12s, color 0.12s;
}
.jv-followup:hover:not(:disabled),
.jv-followup:focus-visible {
	border-color: var(--border-2, var(--border2));
	background: var(--surface-2, var(--card2));
	color: var(--text, var(--ink9));
}
.jv-followup:disabled {
	opacity: 0.55;
	cursor: default;
}
.jv-followup-text {
	min-width: 0;
	overflow-wrap: anywhere;
}
/* Shown on hover or focus only; it keeps no room otherwise. */
.jv-followup-arrow {
	display: none;
	flex: none;
	color: var(--text-3, var(--ink5));
}
.jv-followup:hover:not(:disabled) .jv-followup-arrow,
.jv-followup:focus-visible .jv-followup-arrow {
	display: block;
}
</style>
