<!--
  The message composer — presentational generic core only. All state and
  business logic stay in the host (Task 4 of the PR1 extraction; see
  docs/superpowers/plans/2026-07-24-support-ui-pr1-extraction.md).

  Built in: the bordered box + auto-growing textarea, Enter/Shift+Enter,
  attachment chips, the drag-drop overlay, the hidden file input + 📎 button,
  the "Enter ↵"/"Stop" hint, Send/Stop, and the disclaimer line.

  NOT built in (host-owned, injected via named slots so this component never
  imports chat's dependency graph): the dictation mic, the @/ mention
  dropdown, the wiki-ground toggle, the wiki nudge card, the paste hint.

  **This component NEVER uploads.** File pick / drop / paste emit
  `files-added(File[])` and the host decides upload timing — chat uploads
  eagerly on attach (its `send()` posts the uploaded `{file_url}`), while the
  standalone Support page (PR2) holds local Files and uploads on submit
  (Helpdesk's `media.upload` needs an existing ticket and has no un-attach).
  Attachment chips render purely from the `attachments` display-objects.
-->
<template>
	<!-- Host content directly above the box, in flow (chat's wiki nudge card). -->
	<slot name="above" />
	<div
		class="jv-composer"
		:class="{ 'jv-composer--accent': accent }"
		@dragover.prevent
		@dragenter.prevent="onDragEnter"
		@dragleave.prevent="onDragLeave"
		@drop.prevent="onDrop"
		style="
			position: relative;
			border: 1px solid var(--agent-line, var(--border));
			border-radius: 13px;
			background: var(--surface-2);
			box-shadow: 0 2px 12px rgba(0, 0, 0, 0.07);
			padding: 5px 6px 6px 6px;
			transition: border-color 0.12s, box-shadow 0.12s;
		"
	>
		<div
			v-if="dragActive"
			style="
				position: absolute;
				inset: 0;
				z-index: 40;
				display: flex;
				align-items: center;
				justify-content: center;
				background: var(--cta-bg);
				border: 2px dashed var(--cta);
				border-radius: 13px;
				color: var(--cta);
				font-size: 13px;
				font-weight: 600;
				pointer-events: none;
			"
		>
			Drop image or file to attach
		</div>
		<!-- Host content inside the box, above attachments and text (chat's Reply
		     quote, aerele/jarvis#2191). -->
		<slot name="inside-top" />
		<!-- pending attachments: image thumbnails (Claude-style) + file chips.
		     Purely a projection of the `attachments` prop — an entry with a
		     `preview_url` is a thumbnail, one with `uploading` is the in-flight
		     placeholder pill, anything else is a 📎 chip. -->
		<div
			v-if="attachments.length"
			style="display: flex; flex-wrap: wrap; gap: 8px; padding: 6px 4px 2px"
		>
			<template v-for="(a, i) in attachments" :key="a.key ?? i">
				<!-- In-flight: the product's one loading mark, not a bare word. A
				     recorded clip or a large PDF can take seconds, and a static
				     "Uploading…" gives no sign anything is still alive. -->
				<span v-if="a.uploading" class="jv-att-uploading" role="status" aria-live="polite">
					<JvSpinner :size="20" />
					<span>{{ a.file_name ? `Uploading ${a.file_name}…` : "Uploading…" }}</span>
				</span>
				<!-- Failed: an upload that dies must SAY so. It used to be swallowed,
				     so the file simply never appeared and the user was left thinking
				     the picker was broken. -->
				<span
					v-else-if="a.failed"
					class="jv-att-failed"
					role="alert"
					:title="a.error || ''"
				>
					<svg
						width="13"
						height="13"
						viewBox="0 0 24 24"
						fill="none"
						stroke="currentColor"
						stroke-width="2"
						stroke-linecap="round"
					>
						<circle cx="12" cy="12" r="9" />
						<path d="M12 8v4M12 16h.01" />
					</svg>
					<!-- The reason on the chip itself, not only in a hover title: a phone has no hover. -->
					<span>{{
						a.error ? `${a.file_name}: ${a.error}` : `${a.file_name} failed`
					}}</span>
					<button
						v-if="a.removable"
						type="button"
						class="jv-att-failed-x"
						title="Dismiss"
						@click="$emit('remove-attachment', i)"
					>
						×
					</button>
				</span>
				<span
					v-else-if="a.preview_url"
					:title="a.file_name"
					style="position: relative; display: inline-block; line-height: 0"
				>
					<!-- A real <button> so the thumbnail is keyboard-focusable and
					     Enter/Space open the preview, not just a mouse click. -->
					<button
						type="button"
						:title="'Preview ' + a.file_name"
						@click="a.file_url && emit('preview-attachment', a)"
						style="
							border: none;
							padding: 0;
							background: transparent;
							cursor: zoom-in;
							display: block;
							line-height: 0;
						"
					>
						<img
							:src="a.preview_url"
							alt=""
							style="
								width: 52px;
								height: 52px;
								object-fit: cover;
								border-radius: 9px;
								border: 1px solid var(--border);
								display: block;
							"
						/>
					</button>
					<button
						v-if="a.removable"
						@click.stop="emit('remove-attachment', i)"
						title="Remove"
						style="
							position: absolute;
							top: -7px;
							right: -7px;
							width: 18px;
							height: 18px;
							border-radius: 50%;
							background: var(--text);
							color: var(--surface);
							border: none;
							cursor: pointer;
							font-size: 12px;
							line-height: 1;
							display: flex;
							align-items: center;
							justify-content: center;
							padding: 0;
						"
					>
						×
					</button>
				</span>
				<span
					v-else
					style="
						display: inline-flex;
						align-items: center;
						gap: 5px;
						font-size: 11.5px;
						padding: 3px 5px 3px 9px;
						border-radius: 999px;
						color: var(--text-2);
						background: var(--surface-1);
						border: 1px solid var(--border);
					"
				>
					<!-- The label is a real <button> so a keyboard user can open the
					     preview; the remove × is a sibling, never nested inside it. -->
					<button
						v-if="a.file_url"
						type="button"
						:title="'Preview ' + a.file_name"
						@click="emit('preview-attachment', a)"
						style="
							border: none;
							background: transparent;
							padding: 0;
							font: inherit;
							color: inherit;
							cursor: pointer;
							display: inline-flex;
							align-items: center;
							gap: 5px;
						"
					>
						<svg
							viewBox="0 0 24 24"
							width="14"
							height="14"
							fill="none"
							stroke="currentColor"
							stroke-width="1.8"
							stroke-linecap="round"
							stroke-linejoin="round"
							aria-hidden="true"
							style="flex: none"
						>
							<path
								d="M14.5 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7.5L14.5 2z"
							/>
							<path d="M14 2v6h6" />
						</svg>
						{{ a.file_name }}
					</button>
					<span v-else style="display: inline-flex; align-items: center; gap: 5px"
						><svg
							viewBox="0 0 24 24"
							width="14"
							height="14"
							fill="none"
							stroke="currentColor"
							stroke-width="1.8"
							stroke-linecap="round"
							stroke-linejoin="round"
							aria-hidden="true"
							style="flex: none"
						>
							<path
								d="M14.5 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7.5L14.5 2z"
							/>
							<path d="M14 2v6h6" />
						</svg>
						{{ a.file_name }}</span
					>
					<button
						v-if="a.removable"
						@click.stop="emit('remove-attachment', i)"
						title="Remove"
						style="
							border: none;
							background: transparent;
							cursor: pointer;
							font-size: 14px;
							line-height: 1;
							color: var(--text-3);
						"
					>
						×
					</button>
				</span>
			</template>
		</div>
		<!-- Host popovers anchored to the box (chat's @/ mention dropdown, which
		     is absolutely positioned) plus any in-flow notice that belongs
		     directly above the textarea (chat's paste hint). Placed after the
		     chips so an in-flow notice lands exactly where chat renders it. -->
		<slot name="overlay" />
		<!-- v-model (not :value + a manual emit) so Vue's own vModelText directive
		     keeps handling IME composition: it suppresses the update mid-compose,
		     which a hand-rolled binding would not. Its listener is registered
		     before @input, so the host sees the raw event with the new value
		     already committed — exactly the order chat had inline. -->
		<textarea
			ref="inputEl"
			v-model="text"
			@input="onInputInternal"
			@keydown="onKeydownInternal"
			@paste="onPasteInternal"
			:disabled="disabled"
			rows="1"
			:placeholder="placeholder"
			style="
				width: 100%;
				border: none;
				outline: none;
				resize: none;
				font-family: inherit;
				font-size: 14px;
				line-height: 1.5;
				color: var(--text);
				background: transparent;
				padding: 8px 8px 4px;
			"
			:style="{
				maxHeight: maxHeight + 'px',
				...(disabled ? { opacity: 0.55, cursor: 'not-allowed' } : {}),
			}"
		></textarea>
		<input
			ref="fileInputEl"
			type="file"
			multiple
			style="display: none"
			@change="onFilesPicked"
		/>
		<!-- Host content directly below the input and above the toolbar row (chat's
		     voice-clip chips: recovery / failed / retained / unpersisted). Full-width
		     rows live here, not in #left-toolbar, so they don't disrupt the button row. -->
		<slot name="below-input" />
		<div style="display: flex; align-items: center; gap: 6px; padding: 2px 4px">
			<!-- Host toolbar buttons on the left (chat: mic + 📎 + wiki-ground).
			     `pickFiles` is handed down so a host that takes the slot over can
			     still open this component's own hidden file input. The fallback is
			     the plain attach button the generic composer ships with. -->
			<slot name="left-toolbar" :pick-files="pickFiles">
				<button
					class="jv-iconbtn"
					title="Attach file"
					@click="pickFiles"
					style="
						width: 30px;
						height: 30px;
						display: flex;
						align-items: center;
						justify-content: center;
						background: transparent;
						border: none;
						border-radius: 7px;
						cursor: pointer;
						color: var(--text-3);
					"
				>
					<svg
						width="17"
						height="17"
						viewBox="0 0 24 24"
						fill="none"
						stroke="currentColor"
						stroke-width="1.7"
						stroke-linecap="round"
						stroke-linejoin="round"
					>
						<path
							d="M21.44 11.05l-9.19 9.19a5 5 0 0 1-7.07-7.07l9.19-9.19a3.5 3.5 0 0 1 4.95 4.95l-9.2 9.19a1.5 1.5 0 0 1-2.12-2.12l8.49-8.49"
						/>
					</svg>
				</button>
			</slot>
			<!-- min-width: 0 lets this group shrink (the model picker truncates) so the
			     send button never gets pushed past the edge on a narrow phone. -->
			<div
				style="
					margin-left: auto;
					display: flex;
					align-items: center;
					gap: 6px;
					min-width: 0;
				"
			>
				<!-- Host buttons on the RIGHT (chat: dictation mic + model picker),
				     between the left cluster and the Enter hint + send button. -->
				<slot name="right-toolbar" />
				<!-- While a reply runs, text in the box shows Send next to Stop (the host holds the text until the reply ends). Empty box: Stop alone. -->
				<button
					v-if="!busy || canSteer"
					class="jv-sendbtn"
					:class="{ ready: sendReady }"
					@click="emit('submit')"
					:disabled="!sendReady"
					:title="sendTitle || null"
					:style="{
						flexShrink: 0,
						width: '32px',
						height: '32px',
						display: 'flex',
						alignItems: 'center',
						justifyContent: 'center',
						background: sendReady
							? 'var(--agent-accent, var(--cta))'
							: 'var(--surface-3)',
						border: 'none',
						borderRadius: '8px',
						cursor: sendReady ? 'pointer' : 'default',
					}"
				>
					<svg
						width="16"
						height="16"
						viewBox="0 0 24 24"
						fill="none"
						:stroke="
							sendReady ? 'var(--agent-on-accent, var(--cta-fg))' : 'var(--text-3)'
						"
						stroke-width="2.1"
						stroke-linecap="round"
						stroke-linejoin="round"
					>
						<path d="M12 19V5M5 12l7-7 7 7" />
					</svg>
				</button>
				<!-- Stop: a calm black (light) / white (dark) square button, the size and place of Send (C-17 option A). -->
				<button
					v-if="busy"
					class="jv-stopbtn"
					@click="emit('stop')"
					title="Stop"
					aria-label="Stop generating"
					style="
						flex-shrink: 0;
						width: 32px;
						height: 32px;
						padding: 0;
						display: flex;
						align-items: center;
						justify-content: center;
						background: var(--text);
						border: none;
						border-radius: 8px;
						cursor: pointer;
					"
				>
					<svg width="12" height="12" viewBox="0 0 24 24" aria-hidden="true">
						<rect x="5" y="5" width="14" height="14" rx="3" fill="var(--surface)" />
					</svg>
				</button>
			</div>
		</div>
	</div>
	<div
		v-if="disclaimer"
		style="text-align: center; font-size: 12px; color: var(--text-3); margin-top: 8px"
	>
		{{ disclaimer }}
	</div>
	<slot name="footer" />
</template>

<script setup>
import { computed, ref, watch } from "vue";
import JvSpinner from "@/components/JvSpinner.vue";

const props = defineProps({
	// The composed text. Use with v-model on the host.
	modelValue: { type: String, default: "" },
	// Display-objects ONLY — never File objects, never the host's upload
	// records: { key, file_name, preview_url, removable, uploading }.
	// `preview_url` set → image thumbnail; `uploading` → the in-flight pill.
	attachments: { type: Array, default: () => [] },
	// A turn is in flight: swaps Send for Stop and the hint for "Stop".
	busy: { type: Boolean, default: false },
	// Hard block (Stream E maintenance hold): greys the box + kills Send/Enter so the user
	// cannot type or submit while a hold is active (the banner above says why). Default false.
	disabled: { type: Boolean, default: false },
	// Optional override for whether Send is armed. `null` (the default) derives
	// it from text/attachments; chat passes its own (it also blocks on
	// `sending` and a suspended subscription).
	canSend: { type: Boolean, default: null },
	// A reply is running and the box holds text the host can add to it: Send shows next to Stop.
	canSteer: { type: Boolean, default: false },
	// Tooltip for the Send button. A host that disables Send for a reason the user can't see
	// (chat: a dictation still landing) says why here, so the dead button isn't a mystery.
	sendTitle: { type: String, default: "" },
	placeholder: { type: String, default: "" },
	// Fine print under the box. Empty string hides the line entirely.
	disclaimer: { type: String, default: "" },
	// Auto-grow ceiling, in px — past this the textarea scrolls.
	maxHeight: { type: Number, default: 140 },
	// The host sets --agent-line / --agent-accent / --agent-on-accent (an agent's colour, or Jarvis
	// orange): the box shows a solid border in that colour instead of the brand gradient ring.
	accent: { type: Boolean, default: false },
});

const emit = defineEmits([
	"update:modelValue",
	"submit",
	"stop",
	// (File[]) — picked, dropped or pasted. The HOST uploads; we never do.
	"files-added",
	// (index) — into the `attachments` array as passed in.
	"remove-attachment",
	// (attachment) — the host opens a preview of an already-uploaded pending
	// attachment (image thumbnail or file chip). Only fired for entries with a
	// file_url; the host owns the preview surface.
	"preview-attachment",
	// Raw DOM events, emitted BEFORE this component acts on them, so a host can
	// preventDefault to take the interaction over (chat's mention navigation,
	// prompt history and clipboard-image upload all do exactly that).
	"input",
	"keydown",
	"paste",
]);

const inputEl = ref(null);
const fileInputEl = ref(null);

// Writable proxy so the textarea can use a real v-model (see the template note).
const text = computed({
	get: () => props.modelValue,
	set: (v) => emit("update:modelValue", v),
});

const sendable = computed(() => {
	if (props.disabled) return false;
	return props.canSend === null
		? props.modelValue.trim().length > 0 || props.attachments.length > 0
		: props.canSend;
});

// The Send button's armed state: while a reply runs it follows the canSteer gate, not the send gate.
const sendReady = computed(() =>
	props.busy ? props.canSteer && !props.disabled : sendable.value
);

// ---- auto-grow ----
function autoGrow() {
	const el = inputEl.value;
	if (!el) return;
	el.style.height = "auto";
	el.style.height = Math.min(el.scrollHeight, props.maxHeight) + "px";
}
// Programmatic changes (a restored draft, dictation, prompt-history recall, a
// send that clears the box) only reach us as a new modelValue — flush:"post"
// so the textarea's value is already in the DOM when we measure scrollHeight.
// Typed input is grown synchronously in the handler below instead, so the box
// never lags a frame behind the caret.
watch(() => props.modelValue, autoGrow, { flush: "post" });

// ---- textarea events: emit raw FIRST, then act (unless the host took over) ----
function onInputInternal(e) {
	// v-model has already pushed the new value up; grow, then hand the host the
	// raw event (chat parses @/ mentions off the caret here).
	//
	// DO NOT "optimise" this call away as redundant with the watcher above. Yes,
	// a normal keystroke measures twice per input (here, then post-flush) — but
	// during IME composition Vue's vModelText suppresses the modelValue update
	// entirely, so the watcher does NOT fire and only this call keeps the box
	// growing mid-compose (the pre-extraction inline `autoGrow()` did grow).
	// A dedup flag can't fix that without special-casing the IME path, which is
	// exactly the path that has no other grower.
	autoGrow();
	emit("input", e);
}
function onKeydownInternal(e) {
	emit("keydown", e);
	// The host claimed this key (chat: mention nav, prompt history, its own
	// Enter-to-send) — never double-handle it.
	if (e.defaultPrevented) return;
	// An Enter that CONFIRMS an IME candidate (Japanese/Chinese/Korean) belongs
	// to the composition, not to us. keyCode 229 is the pre-`isComposing`
	// browsers' version of the same signal.
	if (e.isComposing || e.keyCode === 229) return;
	if (e.key === "Enter" && !e.shiftKey) {
		e.preventDefault();
		emit("submit");
	}
}
function onPasteInternal(e) {
	emit("paste", e);
	if (e.defaultPrevented) return;
	const cd = e.clipboardData;
	if (!cd) return;
	// Screenshots / "Copy image" land in .items; a copied image FILE populates
	// .files. Check both, .files first. Images only: a pasted non-image file
	// is left to the browser's normal paste handling.
	const imgs = [];
	for (const f of cd.files || []) {
		if ((f.type || "").startsWith("image/")) imgs.push(f);
	}
	if (!imgs.length) {
		for (const it of cd.items || []) {
			if (it.kind === "file" && (it.type || "").startsWith("image/")) {
				const f = it.getAsFile();
				if (f) imgs.push(f);
			}
		}
	}
	if (!imgs.length) return;
	e.preventDefault();
	emit("files-added", imgs);
}

// ---- file input ----
function pickFiles() {
	fileInputEl.value?.click();
}
function onFilesPicked(e) {
	const picked = Array.from(e.target.files || []);
	// Reset so re-picking the same file still fires `change`.
	e.target.value = "";
	if (picked.length) emit("files-added", picked);
}

// ---- drag and drop ----
// dragDepth guards against the flicker from dragenter/leave firing on children.
const dragActive = ref(false);
let _dragDepth = 0;
function onDragEnter() {
	_dragDepth++;
	dragActive.value = true;
}
function onDragLeave() {
	_dragDepth = Math.max(0, _dragDepth - 1);
	if (!_dragDepth) dragActive.value = false;
}
function onDrop(e) {
	_dragDepth = 0;
	dragActive.value = false;
	const dropped = Array.from((e.dataTransfer && e.dataTransfer.files) || []);
	if (dropped.length) emit("files-added", dropped);
}

function focusInput() {
	inputEl.value?.focus();
}
// `el` is the raw textarea: the host owns caret math (chat's mention insertion
// and edit-and-resend both setSelectionRange on it).
defineExpose({ el: inputEl, focusInput });
</script>

<style scoped>
/* Brand highlight: a soft gradient ring in the logo colours flows around the
   composer edge. It is ALWAYS on (not gated on :focus-within) so it renders in
   every layout state — including when the sidebar is collapsed and focus has
   left the box, which used to blank it out. Drawn by a masked ::after so it
   lays exactly over the 1px edge without having to beat the element's inline
   border/shadow (which would win by specificity). The motion is the conic
   gradient's ANGLE animating, not a rotating element, so the border stays put
   and only the colour travels around it. Kept deliberately light (low opacity +
   thin band) with one bright "spark" stop so the movement still reads. */
@property --jv-comp-angle {
	syntax: "<angle>";
	inherits: false;
	initial-value: 0deg;
}
.jv-composer::after {
	content: "";
	position: absolute;
	inset: 0;
	border-radius: 13px;
	padding: 1.3px;
	/* Base hue from logo tokens in main.css (:root) so a brand retune carries
	   here; the light #cbd6ff stop is the travelling spark that keeps the slow
	   motion legible at this low opacity. */
	background: conic-gradient(
		from var(--jv-comp-angle),
		var(--brand-1),
		var(--brand-2),
		#cbd6ff,
		var(--brand-2),
		var(--brand-1),
		var(--brand-2),
		var(--brand-1)
	);
	/* Held light. The blink animation overrides this while motion is allowed;
	   with reduced motion the animations drop and this static soft value holds. */
	opacity: 0.62;
	/* Mask keeps only the padding band, turning the fill into a border ring. */
	-webkit-mask: linear-gradient(#000 0 0) content-box, linear-gradient(#000 0 0);
	-webkit-mask-composite: xor;
	mask: linear-gradient(#000 0 0) content-box, linear-gradient(#000 0 0);
	mask-composite: exclude;
	animation: jv-comp-flow 2.6s linear infinite, jv-comp-blink 2.6s ease-in-out infinite;
	pointer-events: none;
}
@keyframes jv-comp-flow {
	to {
		--jv-comp-angle: 360deg;
	}
}
/* Gentle blink so the ring visibly breathes rather than looking static. */
@keyframes jv-comp-blink {
	0%,
	100% {
		opacity: 0.5;
	}
	50% {
		opacity: 0.8;
	}
}
/* Reduced motion: hold a still, soft gradient border — no spin, no blink. */
@media (prefers-reduced-motion: reduce) {
	.jv-composer::after {
		animation: none;
	}
}
/* Forced-colors / high-contrast: the masked gradient ring is dropped by the
   system, so guarantee a focus cue with an outline (which the inline border
   cannot override). Keyboard users always get an affordance. */
@media (forced-colors: active) {
	.jv-composer:focus-within {
		outline: 2px solid Highlight;
		outline-offset: 2px;
	}
}
/* The send button inverts to black/white on hover (depends on its base color,
   so the white icon flips to the surface color). !important beats the inline
   background. */
/* Send button: springy lift + arrow nudge on hover, press-in on click, and a
   one-shot pop when it becomes ready (text entered). */
.jv-sendbtn {
	transition: transform 0.16s cubic-bezier(0.34, 1.56, 0.64, 1), background 0.14s ease;
}
.jv-sendbtn svg {
	transition: transform 0.16s ease;
}
.jv-sendbtn:not(:disabled):hover {
	transform: translateY(-2px) scale(1.07);
}
.jv-sendbtn:not(:disabled):hover svg {
	transform: translateY(-2px);
}
.jv-sendbtn:not(:disabled):active {
	transform: scale(0.9);
}
.jv-sendbtn.ready {
	animation: jv-send-pop 0.3s ease;
}
/* Vue scopes @keyframes names, so the keyframe and the `animation:` that
   references it MUST share one scoped block — it travels with .jv-sendbtn. */
@keyframes jv-send-pop {
	0% {
		transform: scale(0.7);
	}
	55% {
		transform: scale(1.15);
	}
	100% {
		transform: scale(1);
	}
}
.jv-sendbtn:hover:not(:disabled) {
	background: var(--agent-accent-hover, var(--text)) !important;
}
.jv-sendbtn:hover:not(:disabled) svg {
	stroke: var(--agent-on-accent, var(--surface)) !important;
}
/* Accent composer (an agent's colour or Jarvis orange): a solid border instead of the animated
   brand ring, and a soft ring in the same colour on focus. The border and shadow are inline, so
   the focus ring needs !important. */
.jv-composer--accent::after {
	display: none;
}
.jv-composer--accent:focus-within {
	border-color: color-mix(in srgb, var(--agent-line) 55%, var(--border)) !important;
	box-shadow: 0 0 0 3px color-mix(in srgb, var(--agent-line) 8%, transparent),
		0 2px 10px color-mix(in srgb, var(--agent-line) 10%, transparent) !important;
}
/* The brand ring of the plain composer (the ::after above) must not look brighter than the accent
   focus: on focus it holds a still, soft value (no blink up to 0.8) and takes the same soft border
   and glow in the brand colour. */
.jv-composer:not(.jv-composer--accent):focus-within {
	border-color: color-mix(in srgb, var(--brand-2) 55%, var(--border)) !important;
	box-shadow: 0 0 0 3px color-mix(in srgb, var(--brand-2) 8%, transparent),
		0 2px 10px color-mix(in srgb, var(--brand-2) 10%, transparent) !important;
}
.jv-composer:not(.jv-composer--accent):focus-within::after {
	animation: jv-comp-flow 2.6s linear infinite;
	opacity: 0.5;
}
@media (prefers-reduced-motion: reduce) {
	.jv-composer:not(.jv-composer--accent):focus-within::after {
		animation: none;
	}
}
/* Stop: var(--text) square with a var(--surface) stop mark; no red, no word. */
.jv-stopbtn:hover {
	filter: brightness(0.92);
}
.jv-dark .jv-stopbtn:hover {
	filter: none;
	opacity: 0.88;
}
.jv-stopbtn:focus-visible {
	outline: 2px solid var(--text);
	outline-offset: 2px;
}
/* buttons invert to black/white on hover (theme-adaptive: black on light,
   white on dark) — var(--text)/var(--surface) flip, with an svg-stroke
   override so the icon stays visible on the inverted background.
   COPIED, not moved: `.jv-iconbtn` is also worn by chat's header buttons and
   by the mic/wiki/nudge buttons it slots back in here, which carry ChatView's
   scope id — so ChatView keeps its own copy of these rules. This copy styles
   the default attach button above (the #left-toolbar fallback).

   MUST STAY IN SYNC — `.jv-iconbtn` lives in THREE places on purpose:
     1. here (scoped to Composer — its default attach button)
     2. `views/ChatView.vue` (scoped — header buttons + the mic/attach/wiki/nudge
        buttons chat slots BACK into this component, which carry ChatView's
        scope id, so these rules cannot reach them)
     3. `assets/settings.css` — GLOBAL, and DELIBERATELY DIFFERENT: the settings
        dialog wants a quiet ghost hover (--surface-2), not this invert. Do not
        "unify" it with these two.
   Hoisting 1+2 into a shared sheet was evaluated and rejected: without the
   `[data-v-*]` attribute these rules go global, and their `!important` would
   then beat settings.css's un-!important ghost hover on SettingsDialog's close
   button — i.e. it would silently restyle the settings dialog. Change the hover
   here and you MUST make the same edit in ChatView. */
.jv-iconbtn:hover {
	background: var(--text) !important;
	color: var(--surface) !important;
}
.jv-iconbtn:hover svg {
	stroke: var(--surface) !important;
}
/* visible keyboard focus (UX #15) */
.jv-sendbtn:focus-visible,
.jv-iconbtn:focus-visible {
	outline: 2px solid var(--cta);
	outline-offset: 2px;
}
/* honor reduced-motion (UX #13) */
@media (prefers-reduced-motion: reduce) {
	.jv-sendbtn.ready {
		animation: none;
	}
}
/* Dark mode: a black hover is invisible on the dark surface and the invert
   would flash a stark white button, so neutral buttons get a subtle elevated
   grey hover and primaries keep their colour (just brighter). */
.jv-dark .jv-iconbtn:hover {
	background: var(--surface-3) !important;
	color: var(--text) !important;
	border-color: var(--border-2) !important;
}
.jv-dark .jv-iconbtn:hover svg {
	stroke: var(--text) !important;
}
.jv-dark .jv-sendbtn:hover:not(:disabled) {
	background: var(--agent-accent-hover, var(--cta)) !important;
	color: var(--cta-fg) !important;
	border-color: var(--agent-accent-hover, var(--cta)) !important;
	filter: brightness(1.18);
}
.jv-dark .jv-sendbtn:hover:not(:disabled) svg {
	stroke: var(--agent-on-accent, var(--cta-fg)) !important;
}

/* Attachment status pills. Both sit in the same row as the thumbnails/chips, so
   they match their height and radius rather than introducing a third shape. */
.jv-att-uploading {
	display: inline-flex;
	align-items: center;
	gap: 7px;
	padding: 4px 9px;
	font-size: 11.5px;
	color: var(--text-3);
	border: 1px solid var(--border);
	border-radius: 8px;
	background: var(--surface);
	max-width: 260px;
}
.jv-att-uploading > span {
	overflow: hidden;
	text-overflow: ellipsis;
	white-space: nowrap;
}
.jv-att-failed {
	display: inline-flex;
	align-items: center;
	gap: 6px;
	padding: 4px 9px;
	font-size: 11.5px;
	color: var(--red);
	border: 1px solid var(--red);
	border-radius: 8px;
	background: var(--red-bg, transparent);
	max-width: 360px;
}
.jv-att-failed > span {
	white-space: normal;
	overflow-wrap: anywhere;
}
.jv-att-failed-x {
	border: none;
	background: transparent;
	color: inherit;
	cursor: pointer;
	font-size: 14px;
	line-height: 1;
	padding: 0 0 0 2px;
}
</style>
