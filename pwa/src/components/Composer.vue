<script setup>
import { computed, ref } from "vue";
import { agentName } from "@/branding";
import AutoModeToggle from "./AutoModeToggle.vue";
import { autoModeView } from "../lib/autoMode";
import { enterSends } from "../lib/composerEnter";
import { haptic } from "../lib/haptics";

// Attachments + dictation + send/stop. Split out of ChatView so the thread
// screen stays about the thread.
const props = defineProps({
	modelValue: { type: String, default: "" },
	sending: { type: Boolean, default: false },
	attachments: { type: Array, default: () => [] },
	micEnabled: { type: Boolean, default: false },
	// Hard block (Stream E maintenance hold): greys the box + kills typing/Send during a hold.
	disabled: { type: Boolean, default: false },
	// The loaded conversation's auto mode (#581). Chosen with the first message
	// on the new-chat screen, so here it is only ever shown, locked.
	autoMode: { type: Boolean, default: false },
	placeholder: { type: String, default: () => `Message ${agentName}…` },
	// Something besides text/files makes the message sendable: a skill picked in the
	// "+" menu (ChatView folds its "/skill_name" token into the message).
	extraSendable: { type: Boolean, default: false },
	// The paperclip; the chat turns it off, its "+" menu has "Add files or photos".
	showAttach: { type: Boolean, default: true },
});
const emit = defineEmits([
	"update:modelValue",
	"send",
	"stop",
	"attach",
	"remove",
	"mic",
	"preview",
]);

// messageCount is never 0 here: an empty chat is created through NewChatView.
const autoView = computed(() =>
	autoModeView({ messageCount: 1, convAutoMode: props.autoMode, armed: false })
);

const inputEl = ref(null);
const fileEl = ref(null);

const uploading = computed(() => props.attachments.some((a) => a.uploading));
// An attachment still uploading is not sendable: the worker would get a
// file_url that doesn't exist yet.
const canSend = computed(
	() =>
		!uploading.value &&
		(props.modelValue.trim().length > 0 ||
			props.attachments.some((a) => a.file_url) ||
			props.extraSendable)
);

function onInput(e) {
	emit("update:modelValue", e.target.value);
	autoGrow();
}

function autoGrow() {
	const el = inputEl.value;
	if (!el) return;
	el.style.height = "auto";
	el.style.height = `${Math.min(el.scrollHeight, 120)}px`;
}

// Send rules live in enterSends (physical keyboard only, never mid-IME).
function onKeydown(e) {
	if (enterSends(e, navigator.userAgent)) {
		e.preventDefault();
		if (canSend.value) emit("send");
	}
}

function tapSend() {
	haptic("tap");
	emit("send");
}

function pick(e) {
	const files = [...(e.target.files || [])];
	if (files.length) emit("attach", files);
	// Reset so picking the same file twice in a row still fires a change event.
	e.target.value = "";
}

function reset() {
	autoGrow();
}
// Focus with the caret at the end, after the host filled the text (a Reply quote).
function focusEnd() {
	const el = inputEl.value;
	if (!el) return;
	autoGrow();
	el.focus();
	el.setSelectionRange(el.value.length, el.value.length);
}
defineExpose({ reset, focusEnd });
</script>

<template>
	<div class="jv-composer jv-safe-bottom">
		<!-- Host content above the attachments and the text (the chat's Reply quote,
		     aerele/jarvis#2191). -->
		<div v-if="$slots.top" class="jv-composer-top"><slot name="top" /></div>
		<div v-if="props.attachments.length" class="jv-atts">
			<div v-for="a in props.attachments" :key="a.key" class="jv-att">
				<!-- Preview triggers are real <button>s: keyboard-focusable and
				     activated by Enter/Space. Disabled until upload completes (no
				     file_url yet), so an in-flight attachment is inert. -->
				<button
					v-if="a.preview"
					type="button"
					class="jv-att-imgbtn"
					:disabled="!a.file_url"
					:aria-label="'Preview ' + a.name"
					@click="emit('preview', a)"
				>
					<img class="jv-att-img" :src="a.preview" :alt="a.name" />
				</button>
				<button
					v-else
					type="button"
					class="jv-att-file jv-att-filebtn"
					:disabled="!a.file_url"
					:aria-label="'Preview ' + a.name"
					@click="emit('preview', a)"
				>
					<svg
						viewBox="0 0 24 24"
						width="16"
						height="16"
						fill="none"
						stroke="currentColor"
						stroke-width="1.8"
						stroke-linecap="round"
						stroke-linejoin="round"
					>
						<path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z" />
						<path d="M14 2v6h6" />
					</svg>
					<span class="jv-att-name">{{ a.name }}</span>
				</button>
				<div v-if="a.uploading" class="jv-att-busy"><span class="jv-spinner" /></div>
				<button
					class="jv-att-x"
					aria-label="Remove attachment"
					@click.stop="emit('remove', a.key)"
				>
					<svg
						viewBox="0 0 24 24"
						width="11"
						height="11"
						fill="none"
						stroke="currentColor"
						stroke-width="2.6"
						stroke-linecap="round"
					>
						<path d="M18 6 6 18M6 6l12 12" />
					</svg>
				</button>
			</div>
		</div>

		<div class="jv-composer-row">
			<input ref="fileEl" type="file" multiple hidden @change="pick" />
			<!-- Host controls before the attach button (chat: the "+" menu); handed this
			     composer's own file picker so its "Add files or photos" opens it. -->
			<slot name="leading" :pick-files="() => fileEl.click()" />
			<button
				v-if="props.showAttach"
				class="jv-icon-btn"
				aria-label="Attach a file"
				:disabled="props.sending || props.disabled"
				@click="fileEl.click()"
			>
				<svg
					viewBox="0 0 24 24"
					width="21"
					height="21"
					fill="none"
					stroke="currentColor"
					stroke-width="1.8"
					stroke-linecap="round"
					stroke-linejoin="round"
				>
					<path
						d="M21.44 11.05l-9.19 9.19a6 6 0 0 1-8.49-8.49l9.19-9.19a4 4 0 0 1 5.66 5.66l-9.2 9.19a2 2 0 0 1-2.83-2.83l8.49-8.48"
					/>
				</svg>
			</button>

			<AutoModeToggle v-if="autoView.visible" :on="autoView.on" :locked="autoView.locked" />

			<div class="jv-pill">
				<textarea
					ref="inputEl"
					rows="1"
					aria-label="Message"
					:value="props.modelValue"
					:placeholder="props.placeholder"
					:disabled="props.disabled"
					:style="props.disabled ? 'opacity:0.55;cursor:not-allowed' : null"
					@input="onInput"
					@keydown="onKeydown"
				/>
			</div>

			<button
				v-if="props.sending"
				class="jv-send is-stop"
				aria-label="Stop"
				@click="emit('stop')"
			>
				<svg viewBox="0 0 24 24" width="14" height="14" fill="currentColor">
					<rect x="6" y="6" width="12" height="12" rx="2" />
				</svg>
			</button>
			<!-- One primary button, as on a phone keyboard app: the mic while there is
			     nothing to send, Send as soon as there is. -->
			<button
				v-else-if="props.micEnabled && !canSend"
				class="jv-send"
				aria-label="Dictate"
				:disabled="props.disabled"
				@click="emit('mic')"
			>
				<svg
					viewBox="0 0 24 24"
					width="22"
					height="22"
					fill="none"
					stroke="currentColor"
					stroke-width="1.8"
					stroke-linecap="round"
					stroke-linejoin="round"
				>
					<path d="M12 2a3 3 0 0 0-3 3v7a3 3 0 0 0 6 0V5a3 3 0 0 0-3-3z" />
					<path d="M19 10v2a7 7 0 0 1-14 0v-2M12 19v3" />
				</svg>
			</button>
			<button
				v-else
				class="jv-send"
				aria-label="Send"
				:disabled="!canSend || props.disabled"
				@click="tapSend"
			>
				<svg
					viewBox="0 0 24 24"
					width="19"
					height="19"
					fill="none"
					stroke="currentColor"
					stroke-width="2.1"
					stroke-linecap="round"
					stroke-linejoin="round"
				>
					<path d="M12 19V5M5 12l7-7 7 7" />
				</svg>
			</button>
		</div>
	</div>
</template>

<style scoped>
.jv-composer {
	flex: none;
	background: var(--bg);
}
/* The slotted Reply quote lines up with the input row below it. */
.jv-composer-top {
	padding: 8px 16px 0;
}
.jv-composer-top:empty {
	display: none;
}
/* 44px everywhere: the pill, the "+" and the primary button share one height and
   bottom edge, so a growing message keeps the buttons on its last line. */
.jv-composer-row {
	display: flex;
	align-items: flex-end;
	gap: 8px;
	padding: 8px 16px;
}
.jv-pill {
	flex: 1;
	min-width: 0;
	min-height: 44px;
	display: flex;
	align-items: flex-end;
	border: 1px solid var(--border2);
	border-radius: 22px;
	background: var(--card);
	padding: 0 16px;
	transition: border-color 150ms ease-out;
}
.jv-pill:focus-within {
	border-color: var(--accent);
}
/* 16px or iOS zooms in on focus. 9px + 24px + 9px + the 2px border = 44px. */
.jv-pill textarea {
	flex: 1;
	min-width: 0;
	resize: none;
	border: 0;
	outline: none;
	background: transparent;
	color: var(--ink9);
	font: inherit;
	font-size: 16px;
	line-height: 24px;
	padding: 9px 0;
	max-height: 144px;
}
.jv-pill textarea::placeholder {
	color: var(--ink5);
}
.jv-send {
	flex: none;
	width: 44px;
	height: 44px;
	display: grid;
	place-items: center;
	border: 0;
	border-radius: 50%;
	background: var(--accent-solid);
	color: var(--on-accent);
	cursor: pointer;
	transition: background-color 150ms ease-out, opacity 150ms ease-out;
}
.jv-send:active:not(:disabled) {
	background: var(--accent);
}
.jv-send:disabled {
	background: var(--card3);
	color: var(--ink4);
	cursor: default;
}
.jv-send.is-stop {
	background: var(--inv-bg);
	color: var(--inv-ink);
}
/* The shared "+" menu trigger (frontend/.../ComposerPlusMenu.vue) is a 30px desk
   button; on the phone it is a 44px round target like the primary button. */
.jv-composer-row :deep(.jv-plus-btn) {
	width: 44px;
	height: 44px;
	border: 1px solid var(--border2);
	border-radius: 50%;
	background: var(--card);
	color: var(--ink7);
}
.jv-composer-row :deep(.jv-plus-btn svg) {
	width: 22px;
	height: 22px;
}

.jv-atts {
	display: flex;
	flex-wrap: wrap;
	gap: 12px;
	padding: 12px 14px 2px;
}
.jv-att {
	position: relative;
}
.jv-att-img {
	display: block;
	width: 52px;
	height: 52px;
	object-fit: cover;
	border: 1px solid var(--border);
	border-radius: 9px;
	background: var(--card2);
}
.jv-att-file {
	display: flex;
	align-items: center;
	gap: 7px;
	max-width: 180px;
	height: 52px;
	padding: 0 10px;
	border: 1px solid var(--border);
	border-radius: 9px;
	background: var(--card2);
	color: var(--ink6);
}
/* The preview trigger is a real <button>; it taps through to the preview sheet
   when uploaded and is disabled (inert, not focusable) while still in flight. */
.jv-att-imgbtn {
	display: block;
	padding: 0;
	border: 0;
	background: none;
	line-height: 0;
	cursor: pointer;
}
.jv-att-filebtn {
	font: inherit;
	text-align: left;
	cursor: pointer;
}
.jv-att-imgbtn:disabled,
.jv-att-filebtn:disabled {
	cursor: default;
}
.jv-att-name {
	font-size: 11.5px;
	font-weight: 500;
	color: var(--ink8);
	overflow: hidden;
	text-overflow: ellipsis;
	white-space: nowrap;
}
.jv-att-busy {
	position: absolute;
	inset: 0;
	display: grid;
	place-items: center;
	border-radius: 9px;
	background: rgba(0, 0, 0, 0.35);
}
.jv-att-x {
	position: absolute;
	top: -6px;
	right: -6px;
	display: grid;
	place-items: center;
	width: 20px;
	height: 20px;
	border: 2px solid var(--bg);
	border-radius: 999px;
	background: var(--inv-bg);
	color: var(--inv-ink);
	cursor: pointer;
	padding: 0;
}
.jv-spinner {
	width: 16px;
	height: 16px;
	border-radius: 50%;
	border: 2px solid rgba(255, 255, 255, 0.35);
	border-top-color: #fff;
	animation: jv-spin 0.7s linear infinite;
}
@keyframes jv-spin {
	to {
		transform: rotate(360deg);
	}
}
</style>
