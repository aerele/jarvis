<template>
	<div
		ref="root"
		class="psc"
		role="dialog"
		aria-live="polite"
		:aria-label="__('Preference suggestion')"
		@mouseenter="hold"
		@mouseleave="release"
		@focusin="hold"
		@focusout="release"
	>
		<!-- saved: receipt with Undo + Manage -->
		<div v-if="state === 'saved'" class="psc-row">
			<span class="psc-text">
				{{ __("Saved: {0} · {1}", [suggestion.type_label, suggestion.value_label]) }}
			</span>
			<button type="button" class="psc-link" :disabled="!!busy" @click="undo">
				{{ __("Undo") }}
			</button>
			<router-link
				:to="{ name: 'SkillsList', hash: '#personalise' }"
				class="psc-link"
				@click="managePersonalise"
				>{{ __("Manage") }}</router-link
			>
		</div>

		<!-- undone -->
		<div v-else-if="state === 'undone'" class="psc-row">
			<span class="psc-text psc-muted">{{ __("Not saved.") }}</span>
		</div>

		<!-- open -->
		<template v-else>
			<div class="psc-head">
				<p class="psc-text">{{ suggestion.text }}</p>
				<button
					type="button"
					class="psc-x"
					:aria-label="__('Close')"
					@click="hide('closed')"
				>
					<svg
						width="14"
						height="14"
						viewBox="0 0 24 24"
						fill="none"
						stroke="currentColor"
						stroke-width="2"
						stroke-linecap="round"
						aria-hidden="true"
					>
						<path d="M6 6l12 12M18 6 6 18" />
					</svg>
				</button>
			</div>
			<p v-if="suggestion.replaces_label" class="psc-muted psc-small">
				{{ __("This replaces: {0}", [suggestion.replaces_label]) }}
			</p>
			<div class="psc-actions">
				<button
					type="button"
					class="psc-primary"
					:disabled="!!busy"
					@click="respond('yes')"
				>
					{{ busy === "yes" ? __("Saving…") : __("Save as default") }}
				</button>
				<button
					type="button"
					class="psc-secondary"
					:disabled="!!busy"
					@click="respond('later')"
				>
					{{ __("Not now") }}
				</button>
				<button type="button" class="psc-link" :disabled="!!busy" @click="respond('no')">
					{{ __("Don't ask again") }}
				</button>
				<button
					v-if="suggestion.evidence && suggestion.evidence.length"
					type="button"
					class="psc-link psc-why"
					:aria-expanded="whyOpen"
					@click="whyOpen = !whyOpen"
				>
					{{ __("Why?") }}
				</button>
			</div>
			<ul v-if="whyOpen" class="psc-why-list">
				<li v-for="(e, i) in suggestion.evidence" :key="i">
					<span class="psc-muted">{{ e.day }}:</span> “{{ e.quote }}”
				</li>
			</ul>
		</template>
	</div>
</template>

<script setup>
// PreferenceSuggestionCard - the in-chat "Make PDF your default?" card. Floats at
// the bottom right of the chat, styled with the chat's own tokens (the wiki-nudge
// look), and hides itself after a few seconds: OPEN_MS for the question, DONE_MS for
// the "Saved · Undo" receipt. The timer pauses while the pointer or keyboard focus is
// on the card, so it never disappears mid-click. Emits `done(reason)` when it goes:
// "later" / "no" (answered), "timeout" / "closed" (left alone: the server only waits
// longer before offering it again, never declines), "finished" (after Yes / Undo).
import { ref, onMounted, onBeforeUnmount } from "vue";
import { toast } from "frappe-ui";
import { respondToSuggestion, undoPreference, markSuggestionSeen } from "@/api/preferences";
import { errHtml } from "@/lib/errors";
import { __ } from "@/lib/i18n";

const OPEN_MS = 10000;
const DONE_MS = 6000;

const props = defineProps({
	suggestion: { type: Object, required: true },
});
const emit = defineEmits(["done"]);

const state = ref("open"); // open | saved | undone
const busy = ref(null);
const whyOpen = ref(false);
const savedPreference = ref(null);
const root = ref(null);

let timer = null;
let remaining = OPEN_MS;
let startedAt = 0;
let paused = false;

// The countdown only runs while the user can actually see the card: pointer or
// keyboard focus on it, or the tab being hidden, holds it.
let holds = 0;
function pageHidden() {
	return typeof document !== "undefined" && document.visibilityState === "hidden";
}
function start(ms) {
	clearTimeout(timer);
	remaining = ms;
	startedAt = Date.now();
	if (!paused && !pageHidden()) timer = setTimeout(timeUp, remaining);
	else if (pageHidden()) paused = true;
}
function onVisibility() {
	if (pageHidden()) pause();
	else if (!holds) resume();
}
function pause() {
	if (paused) return;
	paused = true;
	clearTimeout(timer);
	remaining = Math.max(1000, remaining - (Date.now() - startedAt));
}
function resume() {
	if (!paused) return;
	paused = false;
	startedAt = Date.now();
	timer = setTimeout(timeUp, remaining);
}
function hold() {
	holds += 1;
	pause();
}
function release() {
	holds = Math.max(0, holds - 1);
	if (!holds && !pageHidden()) resume();
}
function timeUp() {
	if (busy.value) return start(2000); // never vanish mid-request
	hide(state.value === "open" ? "timeout" : "finished");
}
function hide(reason) {
	clearTimeout(timer);
	emit("done", reason);
}

async function respond(action) {
	busy.value = action;
	try {
		const out = await respondToSuggestion(props.suggestion.name, action);
		if (action === "yes") {
			savedPreference.value = out && out.preference;
			state.value = "saved";
			start(DONE_MS);
		} else {
			hide(action);
		}
	} catch (e) {
		toast.error(errHtml(e));
	} finally {
		busy.value = null;
	}
}

async function undo() {
	if (!savedPreference.value) return;
	busy.value = "undo";
	try {
		await undoPreference(savedPreference.value.name);
		state.value = "undone";
		start(DONE_MS / 2);
	} catch (e) {
		toast.error(errHtml(e));
	} finally {
		busy.value = null;
	}
}

function managePersonalise() {
	// Open Personalise on My Preferences (the tab remembers its last view).
	try {
		localStorage.setItem("jarvis-personalise-tab", "preferences");
	} catch {
		/* storage unavailable */
	}
	hide("finished");
}

onMounted(() => {
	// A fixed corner card is on screen as soon as it mounts.
	markSuggestionSeen(props.suggestion.name).catch(() => {});
	document.addEventListener("visibilitychange", onVisibility);
	start(OPEN_MS);
});
onBeforeUnmount(() => {
	clearTimeout(timer);
	document.removeEventListener("visibilitychange", onVisibility);
});

defineExpose({ OPEN_MS, DONE_MS });
</script>

<style scoped>
/* The chat's own tokens (--surface-2, --border, --text, --text-2, --cta) and the
   wiki nudge / composer look: soft lift, 13px radius, the same slide-in. */
.psc {
	position: fixed;
	right: 24px;
	/* above the composer, so it never covers the send button */
	bottom: 132px;
	z-index: 60;
	width: 360px;
	max-width: calc(100vw - 32px);
	display: flex;
	flex-direction: column;
	gap: 8px;
	padding: 12px 12px 10px 14px;
	background: var(--surface-2, #fff);
	border: 1px solid var(--border, #e5e5e5);
	border-radius: 13px;
	box-shadow: 0 6px 24px rgba(0, 0, 0, 0.12);
	color: var(--text, #171717);
	font-family: "Inter", system-ui, sans-serif;
	font-size: 13px;
	animation: psc-in 0.32s cubic-bezier(0.22, 0.61, 0.36, 1) both;
}
@keyframes psc-in {
	from {
		opacity: 0;
		transform: translateY(8px);
	}
	to {
		opacity: 1;
		transform: none;
	}
}
@media (prefers-reduced-motion: reduce) {
	.psc {
		animation: none;
	}
}
.psc-head {
	display: flex;
	align-items: flex-start;
	gap: 8px;
}
.psc-row {
	display: flex;
	align-items: center;
	flex-wrap: wrap;
	gap: 6px 10px;
}
.psc-text {
	flex: 1;
	min-width: 0;
	margin: 0;
	line-height: 1.45;
}
.psc-muted {
	color: var(--text-2, #6b6b6b);
}
.psc-small {
	margin: 0;
	font-size: 12px;
}
.psc-actions {
	display: flex;
	align-items: center;
	flex-wrap: wrap;
	gap: 6px;
}
.psc-primary,
.psc-secondary {
	border-radius: 8px;
	padding: 5px 10px;
	font-family: inherit;
	font-size: 12.5px;
	cursor: pointer;
}
.psc-primary {
	border: 1px solid transparent;
	background: var(--cta, #171717);
	color: #fff;
}
.psc-secondary {
	border: 1px solid var(--border, #e5e5e5);
	background: transparent;
	color: var(--text, #171717);
}
.psc-primary:disabled,
.psc-secondary:disabled,
.psc-link:disabled {
	opacity: 0.6;
	cursor: default;
}
.psc-secondary:hover:not(:disabled) {
	background: var(--surface-1, #f5f5f5);
}
.psc-link {
	border: none;
	background: transparent;
	padding: 4px 6px;
	font-family: inherit;
	font-size: 12px;
	color: var(--text-2, #6b6b6b);
	text-decoration: underline;
	cursor: pointer;
	border-radius: 6px;
}
.psc-link:hover:not(:disabled) {
	color: var(--text, #171717);
	background: var(--surface-1, #f5f5f5);
}
.psc-why {
	margin-left: auto;
}
.psc-why-list {
	margin: 0;
	padding-left: 16px;
	font-size: 12px;
	color: var(--text, #171717);
}
.psc-x {
	flex: none;
	display: flex;
	align-items: center;
	justify-content: center;
	width: 24px;
	height: 24px;
	border: none;
	background: transparent;
	border-radius: 6px;
	color: var(--text-2, #6b6b6b);
	cursor: pointer;
}
.psc-x:hover {
	background: var(--surface-1, #f5f5f5);
	color: var(--text, #171717);
}
</style>
