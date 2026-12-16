<!--
  Inline card under a reply the owner marked Bad: "What went wrong?". Optional; Skip or X only
  closes it (the Bad reaction stays). Send posts the rating again with the chip and note folded
  into the note, then shows a thanks line for 3 s and closes. The parent decides when it is open.
-->
<template>
	<div class="jv-badcard" :class="{ 'jv-badcard-fade': fading }" data-bad-card>
		<p v-if="sent" class="jv-badcard-thanks" data-thanks>
			<span aria-hidden="true">&#10003;</span> Thanks. Jarvis will use this to do better.
		</p>
		<template v-else>
			<div class="flex items-center gap-2 rounded-t-lg bg-surface-gray-1 px-3 py-2">
				<span class="text-sm font-medium text-ink-gray-8">What went wrong?</span>
				<span class="text-xs text-ink-gray-5">Optional</span>
				<Button
					variant="ghost"
					size="sm"
					class="ml-auto"
					data-act="close"
					aria-label="Close"
					@click="emit('close')"
				>
					<template #icon>
						<svg
							width="14"
							height="14"
							viewBox="0 0 24 24"
							fill="none"
							stroke="currentColor"
							stroke-width="1.8"
							stroke-linecap="round"
							aria-hidden="true"
						>
							<path d="M18 6 6 18M6 6l12 12" />
						</svg>
					</template>
				</Button>
			</div>
			<div class="flex flex-col gap-3 p-3">
				<div class="flex flex-wrap gap-1.5">
					<button
						v-for="c in CHIPS"
						:key="c"
						type="button"
						data-chip
						:aria-pressed="String(chip === c)"
						class="rounded-md border px-2.5 py-1.5 text-left text-sm"
						:class="
							chip === c
								? 'border-outline-gray-4 bg-surface-gray-2 font-medium'
								: 'border-outline-gray-2'
						"
						@click="chip = c"
					>
						{{ c }}
					</button>
				</div>
				<FormControl
					v-model="note"
					type="textarea"
					variant="subtle"
					:rows="3"
					maxlength="1000"
					placeholder="Tell Jarvis what to fix"
					aria-label="Tell Jarvis what to fix"
				/>
				<div class="flex items-center gap-2">
					<Button
						label="Send"
						variant="solid"
						data-act="send"
						:disabled="!canSend"
						@click="send"
					/>
					<Button label="Skip" variant="ghost" data-act="skip" @click="emit('close')" />
				</div>
			</div>
		</template>
	</div>
</template>

<script setup>
import { computed, onBeforeUnmount, ref } from "vue";
import { Button, FormControl } from "frappe-ui";
import * as api from "@/api";

const props = defineProps({
	// The reply (chat message name) the feedback is about.
	messageId: { type: String, required: true },
});
const emit = defineEmits(["close"]);

const CHIPS = ["Wrong answer", "Wrong numbers", "Didn't do what I asked", "Too slow", "Other"];
const THANKS_MS = 3000;
const FADE_MS = 300;

const chip = ref("");
const note = ref("");
const sent = ref(false);
const fading = ref(false);
const timers = [];

// Nothing picked and nothing typed: there is nothing to add, so Send stays off (Skip closes).
const canSend = computed(() => !!chip.value || !!note.value.trim());

function send() {
	if (!canSend.value || sent.value) return;
	const text = note.value.trim();
	const body = chip.value && text ? `${chip.value}: ${text}` : chip.value || text;
	api.submitFeedback(props.messageId, "down", body).catch(() => {}); // best-effort, like the tap
	sent.value = true;
	timers.push(setTimeout(() => (fading.value = true), THANKS_MS - FADE_MS));
	timers.push(setTimeout(() => emit("close"), THANKS_MS));
}

onBeforeUnmount(() => timers.forEach(clearTimeout));
</script>

<style scoped>
.jv-badcard {
	width: 100%;
	max-width: 560px;
	border: 1px solid var(--outline-gray-2, #e2e2e2);
	border-radius: 8px;
	transition: opacity 0.3s ease;
}
/* The chat's forms-plugin reset (index.css) beats frappe-ui's subtle variant on a bare textarea and
   leaves a heavy outline on focus. Written out here like DraftEditForm's inputs: filled grey,
   no outline, the soft accent ring on focus. */
.jv-badcard :deep(textarea) {
	width: 100%;
	box-sizing: border-box;
	font-size: 13px;
	color: var(--text);
	background: var(--surface-gray-2, #f3f3f3);
	border: 1px solid transparent;
	border-radius: 7px;
	padding: 6px 9px;
	outline: none;
	resize: vertical;
	transition: border-color 0.12s, box-shadow 0.12s;
}
.jv-badcard :deep(textarea:focus),
.jv-badcard :deep(textarea:focus-visible) {
	outline: none;
	border-color: var(--cta);
	box-shadow: 0 0 0 3px var(--cta-bg);
}
.jv-badcard-fade {
	opacity: 0;
}
.jv-badcard-thanks {
	margin: 0;
	padding: 8px 12px;
	font-size: 13px;
	color: var(--text-2, inherit);
}
</style>
