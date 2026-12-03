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
			<Button
				variant="ghost"
				size="sm"
				:label="__('Undo')"
				:loading="busy === 'undo'"
				:disabled="!!busy"
				@click="undo"
			/>
			<Button
				variant="ghost"
				size="sm"
				:label="__('Manage')"
				:route="{ name: 'SkillsList', hash: '#personalise' }"
				@click="managePersonalise"
			/>
		</div>

		<!-- undone -->
		<div v-else-if="state === 'undone'" class="psc-row">
			<span class="psc-text psc-muted">{{ __("Not saved.") }}</span>
		</div>

		<!-- open -->
		<template v-else>
			<div class="psc-head">
				<p class="psc-text">{{ suggestion.text }}</p>
				<Button
					variant="ghost"
					size="sm"
					icon="x"
					:label="__('Close')"
					@click="hide('closed')"
				/>
			</div>
			<p v-if="suggestion.replaces_label" class="psc-muted psc-small">
				{{ __("This replaces: {0}", [suggestion.replaces_label]) }}
			</p>
			<div class="psc-actions">
				<Button
					variant="solid"
					size="sm"
					:label="__('Save as default')"
					:loading="busy === 'yes'"
					:disabled="!!busy"
					@click="respond('yes')"
				/>
				<Button
					variant="subtle"
					size="sm"
					:label="__('Not now')"
					:loading="busy === 'later'"
					:disabled="!!busy"
					@click="respond('later')"
				/>
				<Button
					variant="ghost"
					size="sm"
					:label="__('Don\'t ask again')"
					:loading="busy === 'no'"
					:disabled="!!busy"
					@click="respond('no')"
				/>
				<Button
					v-if="suggestion.evidence && suggestion.evidence.length"
					variant="ghost"
					size="sm"
					class="psc-why"
					:label="__('Why?')"
					:aria-expanded="whyOpen"
					@click="whyOpen = !whyOpen"
				/>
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
// PreferenceSuggestionCard - the in-chat "Make PDF your default?" card. Sits in the
// chat column just above the composer, like the wiki nudge, styled with the chat's
// own tokens and frappe-ui Buttons (theme-aware, so they read in dark mode). The
// question stays until the user answers it or closes it: it never hides by itself.
// After an answer, the receipt hides itself: "Saved · Undo" after DONE_MS, "Not
// saved" after DONE_MS / 2. That timer pauses while the pointer or keyboard focus is on the card, or the tab is
// hidden, so it never disappears mid-click. Emits `done(reason)` when it goes:
// "later" / "no" (answered), "closed" (closed with X: the server only waits longer
// before offering it again, never declines), "finished" (after Yes / Undo).
import { ref, onMounted, onBeforeUnmount } from "vue";
import { Button, toast } from "frappe-ui";
import { respondToSuggestion, undoPreference, markSuggestionSeen } from "@/api/preferences";
import { errHtml } from "@/lib/errors";
import { __ } from "@/lib/i18n";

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
let remaining = DONE_MS;
let startedAt = 0;
let paused = false;
let running = false; // only the receipt counts down

// The receipt's countdown pauses while the pointer or keyboard focus is on the
// card, or the tab is hidden.
let holds = 0;
function pageHidden() {
	return typeof document !== "undefined" && document.visibilityState === "hidden";
}
function start(ms) {
	clearTimeout(timer);
	running = true;
	paused = holds > 0;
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
	if (!running || paused) return;
	paused = true;
	clearTimeout(timer);
	remaining = Math.max(1000, remaining - (Date.now() - startedAt));
}
function resume() {
	if (!running || !paused) return;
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
	hide("finished");
}
function hide(reason) {
	clearTimeout(timer);
	running = false;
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
		if (e?.exc_type === "SuggestionClosedError") {
			// Already settled elsewhere: nothing left to answer, so close the card.
			toast.info(__("This suggestion was already answered."));
			hide("finished");
			return;
		}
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
	// The card sits right above the composer, so it is on screen as soon as it mounts.
	markSuggestionSeen(props.suggestion.name).catch((e) => {
		// Not critical: an unmarked card only goes back to Ready instead of
		// waiting longer. Keep a trace for debugging.
		console.warn("preference card: mark seen failed", e);
	});
	document.addEventListener("visibilitychange", onVisibility);
});
onBeforeUnmount(() => {
	clearTimeout(timer);
	document.removeEventListener("visibilitychange", onVisibility);
});

defineExpose({ DONE_MS });
</script>

<style scoped>
/* The chat's own tokens (--surface-2, --border, --text, --text-2) and the
   wiki nudge / composer look: soft lift, 13px radius, the same slide-in. It sits
   in the composer's "above" slot, so it takes the chat column's width. */
.psc {
	box-sizing: border-box;
	width: 100%;
	margin: 0 0 8px;
	display: flex;
	flex-direction: column;
	gap: 8px;
	padding: 12px 12px 10px 14px;
	background: var(--surface-2, #fff);
	border: 1px solid var(--border, #e5e5e5);
	border-radius: 13px;
	box-shadow: 0 2px 12px rgba(0, 0, 0, 0.07);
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
.psc-why {
	margin-left: auto;
}
.psc-why-list {
	margin: 0;
	padding-left: 16px;
	font-size: 12px;
	color: var(--text, #171717);
}
</style>
