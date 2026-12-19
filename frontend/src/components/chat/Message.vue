<!--
  A single chat/thread message, presentational only — all state and business
  logic (which message is "copied", failed-send retry, edit-and-resend, the
  markdown/HTML renderer) live in the parent. Two variants:
    - "bubble": right-aligned chat user message (implemented here, Task 2 of
      the PR1 extraction — see docs/superpowers/plans/2026-07-24-support-ui-
      pr1-extraction.md).
    - "row": left-aligned assistant/support-agent message with an identity
      line + markdown/HTML body (Task 3; stubbed here so the props/emits
      interface is final and Task 3 only has to fill in the template).
  Shared with the standalone Support page (PR2): a support customer message
  is also variant="bubble"; a support agent reply is variant="row" with a
  round human avatar via the #avatar slot (vs. chat's JarvisMark).

  The bubble renders `html` when supplied (support passes DOMPurify'd Helpdesk
  HTML) and `text` otherwise. Chat passes only `text`, so for chat `html` is
  "", `v-if="text || html"` is identical to the old `v-if="text"`, and the text
  branch renders verbatim. `white-space: normal` on the html div is required
  because the bubble sets `pre-wrap` for chat's plain text, which would
  otherwise render every newline *between* the tags of an email body as a
  blank line.

  Attachments render as an image thumbnail when they are one and as a file
  chip when they are not — a support agent's PDF or log file is the primary
  reply payload, and before the chip it rendered as nothing at all. Chat is
  unaffected: its bubble attachments are image-only, and its row supplies
  #below-body, which gates the built-in trailer off entirely.

  Rationale lives HERE and not as a comment inside <template> on purpose:
  Vue keeps template comments as real DOM comment nodes, and the
  message-bubble/message-row snapshots assert on `w.html()` — a comment in
  there would land in every snapshot.
-->
<template>
	<template v-if="variant === 'bubble'">
		<div class="jv-umsg" style="display: flex; flex-direction: column; align-items: flex-end">
			<div
				v-if="text || html"
				class="jv-ububble"
				style="
					max-width: 78%;
					min-width: 0;
					background: var(--agent-bubble, var(--surface-2));
					border: 1px solid var(--agent-bubble-line, var(--border));
					border-radius: 14px 14px 4px 14px;
					padding: 10px 14px;
					font-size: 14px;
					line-height: 1.5;
					color: var(--text);
					white-space: pre-wrap;
					overflow-wrap: anywhere;
				"
			>
				<div
					v-if="html"
					class="jv-md-body"
					:class="bodyClass"
					style="white-space: normal"
					v-html="html"
					ref="bodyEl"
					@click="onBodyClick"
					@scroll.capture="onBodyScroll"
				/>
				<template v-else-if="quoted.quote">
					<div class="jv-uquote">{{ quoted.quote }}</div>
					<span>{{ quoted.rest }}</span>
				</template>
				<template v-else>{{ text }}</template>
			</div>
			<DeliveryStatus
				v-if="failed || ['checking', 'delivered'].includes(deliveryState)"
				:state="deliveryState"
				:note="deliveryNote"
				@retry="emit('retry')"
				@dismiss="emit('dismiss')"
				@retry-same="emit('retry-same')"
			/>
			<!-- attached images → same clickable thumbnail + preview as generated ones -->
			<template v-for="cv in attachments || []" :key="cv.name">
				<button
					v-if="!imagesAsChips && cv.type === 'image' && cv.file_url"
					class="jv-img-artifact"
					@click="emit('open-attachment', cv)"
					:title="'Open ' + cv.title"
					style="margin-top: 8px; cursor: zoom-in"
				>
					<img :src="cv.file_url" :alt="cv.title" loading="lazy" />
				</button>
				<a
					v-else-if="cv.file_url"
					class="jv-file-chip"
					:href="cv.file_url"
					target="_blank"
					rel="noopener"
					:title="'Preview ' + cv.title"
					@click.prevent="emit('open-attachment', cv)"
				>
					<svg
						class="jv-file-clip"
						aria-hidden="true"
						viewBox="0 0 24 24"
						fill="none"
						stroke="currentColor"
						stroke-width="1.8"
						stroke-linecap="round"
						stroke-linejoin="round"
					>
						<path
							d="M14.5 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7.5L14.5 2z"
						/>
						<path d="M14 2v6h6" /></svg
					>{{ cv.title }}
				</a>
			</template>
			<div class="jv-msgbar">
				<!-- sent-time: revealed with the bar on hover; its own hover
				     (native title) gives the full day-date-month-year-time.
				     Order: time → edit → copy (edit before copy). -->
				<span v-if="timestamp" class="jv-msgtime" :title="timestampFull">{{
					timestamp
				}}</span>
				<button
					v-if="editable"
					class="jv-msgbtn"
					@click="emit('edit')"
					title="Edit & resend"
				>
					<svg
						width="14"
						height="14"
						viewBox="0 0 24 24"
						fill="none"
						stroke="currentColor"
						stroke-width="1.8"
						stroke-linecap="round"
						stroke-linejoin="round"
					>
						<path d="M11 4H4a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2v-7" />
						<path d="M18.5 2.5a2.12 2.12 0 0 1 3 3L12 15l-4 1 1-4 9.5-9.5z" />
					</svg>
				</button>
				<button
					v-if="copyable"
					class="jv-msgbtn"
					@click="emit('copy')"
					:title="copied ? 'Copied' : 'Copy'"
				>
					<svg
						v-if="copied"
						width="14"
						height="14"
						viewBox="0 0 24 24"
						fill="none"
						stroke="var(--green)"
						stroke-width="2.2"
						stroke-linecap="round"
						stroke-linejoin="round"
					>
						<path d="M20 6 9 17l-5-5" />
					</svg>
					<svg
						v-else
						width="14"
						height="14"
						viewBox="0 0 24 24"
						fill="none"
						stroke="currentColor"
						stroke-width="1.8"
						stroke-linecap="round"
						stroke-linejoin="round"
					>
						<rect x="9" y="9" width="13" height="13" rx="2" />
						<path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1" />
					</svg>
				</button>
			</div>
		</div>
	</template>
	<template v-else>
		<div class="jv-amsg" :class="{ 'jv-settling': settling }" style="display: flex; gap: 12px">
			<slot v-if="!boxed" name="avatar" />
			<div style="flex: 1; min-width: 0">
				<!-- support-agent identity line: name + role + time. Chat's
				     assistant passes no `sender`, so this never renders there. -->
				<div v-if="sender" class="jv-msg-who">
					<b class="jv-msg-name">{{ sender }}</b>
					<span v-if="role" class="jv-msg-role">{{ role }}</span>
					<span v-if="timestamp" class="jv-msg-when">{{ timestamp }}</span>
				</div>
				<!-- boxed (chat): the reply sits in one grey box (steps line + text);
				     cards, notices and the metabar stay outside it, under it. -->
				<template v-if="boxed">
					<!-- Working (C-20): ONE row, the avatar or mark and one status word. No streamed text
					     is painted until the turn ends; cards that need the user still slot in below. -->
					<div
						v-if="showLoader"
						class="jv-live-row"
						:class="{ 'jv-live-out': loaderLeaving }"
						role="status"
						aria-live="polite"
					>
						<span class="jv-live-av"><slot name="avatar" /></span>
						<span class="jv-live-wordbox">
							<!-- Old and new words overlap (the leaving one is lifted out of flow): a
							     cross-fade, no slide, so no out-in mode. -->
							<Transition :name="reduced ? '' : 'jv-live-word'">
								<span
									:key="shownWord"
									class="jv-live-word"
									:class="{ 'jv-live-shimmer': !reduced }"
									>{{ shownWord }}</span
								>
							</Transition>
						</span>
						<slot name="loader-extra" />
					</div>
					<!-- A turn waiting for a slot keeps its one queued line; a finished reply has no steps line. -->
					<div v-else-if="boxHead" class="jv-reply-plain">
						<slot name="box-head" />
					</div>
					<div v-if="html && !showLoader" class="jv-reply-box">
						<div
							class="jv-md-body"
							:class="[bodyClass, { 'jv-reveal': revealing && !reduced }]"
							style="font-size: 14px; line-height: 1.6; color: var(--text)"
							v-html="html"
							ref="bodyEl"
							@click="onBodyClick"
							@scroll.capture="onBodyScroll"
							@animationend="onRevealEnd"
						></div>
					</div>
					<div class="jv-reply-notice">
						<slot name="notice" />
					</div>
					<slot name="above-body" />
				</template>
				<template v-else>
					<slot name="above-body" />
					<slot :name="noticeBefore" />
					<!-- v-html body: markdown (chat, bodyClass="jv-md") or bare
					     Helpdesk HTML (support, bodyClass="jv-html"). Both style
					     blocks live in this component's scoped <style> and use
					     :deep() because v-html children carry no scope id. The base
					     font/line/color match chat's assistant body exactly. -->
					<div
						class="jv-md-body"
						:class="bodyClass"
						style="font-size: 14px; line-height: 1.6; color: var(--text)"
						v-html="html"
						ref="bodyEl"
						@click="onBodyClick"
						@scroll.capture="onBodyScroll"
					></div>
					<slot :name="noticeAfter" />
				</template>
				<slot name="below-body" />
				<!-- Built-in trailer (attachments + Copy bar) for consumers that
				     do NOT take over the post-body region via #below-body — i.e.
				     the standalone Support page (PR2). Chat provides #below-body
				     (its canvas loop + metabar live there, byte-identical), so
				     this stays hidden for chat and never double-renders. -->
				<template v-if="!hasBelowBody">
					<template v-for="cv in attachments || []" :key="cv.name">
						<button
							v-if="!imagesAsChips && cv.type === 'image' && cv.file_url"
							class="jv-img-artifact"
							@click="emit('open-attachment', cv)"
							:title="'Open ' + cv.title"
						>
							<img :src="cv.file_url" :alt="cv.title" loading="lazy" />
						</button>
						<a
							v-else-if="cv.file_url"
							class="jv-file-chip"
							:href="cv.file_url"
							target="_blank"
							rel="noopener"
						>
							<svg
								class="jv-file-clip"
								aria-hidden="true"
								viewBox="0 0 24 24"
								fill="none"
								stroke="currentColor"
								stroke-width="1.8"
								stroke-linecap="round"
								stroke-linejoin="round"
							>
								<path
									d="M14.5 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7.5L14.5 2z"
								/>
								<path d="M14 2v6h6" /></svg
							>{{ cv.title }}
						</a>
					</template>
					<div v-if="copyable" class="jv-msgbar">
						<span v-if="timestamp" class="jv-msgtime" :title="timestampFull">{{
							timestamp
						}}</span>
						<button
							class="jv-msgbtn"
							@click="emit('copy')"
							:title="copied ? 'Copied' : 'Copy'"
						>
							<svg
								v-if="copied"
								width="14"
								height="14"
								viewBox="0 0 24 24"
								fill="none"
								stroke="var(--green)"
								stroke-width="2.2"
								stroke-linecap="round"
								stroke-linejoin="round"
							>
								<path d="M20 6 9 17l-5-5" />
							</svg>
							<svg
								v-else
								width="14"
								height="14"
								viewBox="0 0 24 24"
								fill="none"
								stroke="currentColor"
								stroke-width="1.8"
								stroke-linecap="round"
								stroke-linejoin="round"
							>
								<rect x="9" y="9" width="13" height="13" rx="2" />
								<path
									d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"
								/>
							</svg>
						</button>
					</div>
				</template>
			</div>
		</div>
	</template>
</template>

<script setup>
import { computed, onBeforeUnmount, onMounted, ref, useSlots, watch } from "vue";
import { splitQuote } from "@jsshared/reply_quote.mjs";
import DeliveryStatus from "./DeliveryStatus.vue";
import { createWordGate } from "@/lib/wordGate";

// A step word stays at least this long; the loader row fades out in LOADER_FADE_MS.
const WORD_MIN_MS = 2000;
const LOADER_FADE_MS = 140;
// The reveal sweep (CSS .jv-reveal, 0.6s) plus a margin; the fallback below ends it if animationend never fires.
const REVEAL_MS = 700;

const props = defineProps({
	// 'bubble' (right-aligned chat/support-customer message) | 'row'
	// (left-aligned assistant/support-agent message with identity + body).
	variant: { type: String, default: "bubble" },
	// Pre-rendered, sanitized HTML body. Chat passes `render()` + linkify
	// output to variant="row"; support passes DOMPurify'd Helpdesk
	// Communication HTML (with the /files/ → proxy rewrite already applied) to
	// BOTH variants — its customer-side messages are email-backed HTML too, and
	// flattening them to text would collapse <p>a</p><p>b</p> into "ab".
	html: { type: String, default: "" },
	// Which body-style block `html` gets: 'jv-md' (markdown, chat) or
	// 'jv-html' (bare element HTML, support tickets). Both variants.
	bodyClass: { type: String, default: "jv-md" },
	// #notice: a status or error card for the reply, above the body by default. A reply cut off
	// mid-answer shows what it wrote first (noticeAfterBody), then the card.
	noticeAfterBody: { type: Boolean, default: false },
	// Plain bubble text — the variant="bubble" body when no `html` is passed.
	// Chat always uses this branch.
	text: { type: String, default: "" },
	// Canvas/attachment records: { name, type, title, file_url, ... }.
	attachments: { type: Array, default: () => [] },
	// Identity line for variant="row" — sender name + role (support agent).
	sender: { type: String, default: "" },
	role: { type: String, default: "" },
	// Rendered short time (hover bar) and full date/time (native title).
	timestamp: { type: String, default: "" },
	timestampFull: { type: String, default: "" },
	// Show the Edit-and-resend button (chat user bubbles only).
	editable: { type: Boolean, default: false },
	// Show the Copy button.
	copyable: { type: Boolean, default: true },
	// The just-copied tick state (parent owns the "which message" bookkeeping).
	copied: { type: Boolean, default: false },
	// A failed-to-send user message: shows "Not sent" + Retry instead of the
	// hover bar.
	failed: { type: Boolean, default: false },
	deliveryState: { type: String, default: "" },
	deliveryNote: { type: String, default: "" },
	// Render an image attachment as the same filename chip as every other file
	// (click through to view it) instead of an inline cropped thumbnail. Chat's
	// generated-canvas images (charts/diagrams) rely on the thumbnail staying
	// visible inline, so this defaults false there; Support turns it on - a
	// customer's photo attachment showing a preview read as a worse "vague"
	// crop than just naming the file, per feedback.
	imagesAsChips: { type: Boolean, default: false },
	// Chat only: the reply sits in a grey box; `boxHead` says the #box-head slot has a line to show.
	boxed: { type: Boolean, default: false },
	boxHead: { type: Boolean, default: false },
	// The steps line is a settled one: with no text to hold it, it sits plain, outside any box.
	plainHead: { type: Boolean, default: false },
	// Chat only (C-20): the turn is still running. The row shows one loader line (the slotted
	// avatar plus `word`) and paints no text; when it turns false the reply appears whole, once.
	working: { type: Boolean, default: false },
	word: { type: String, default: "Thinking" },
	// Draw a leading Markdown blockquote of `text` (a Reply to part of an earlier
	// reply, aerele/jarvis#2191) as a quote block above the question. Chat only.
	quotes: { type: Boolean, default: false },
});

const emit = defineEmits([
	"edit",
	"copy",
	"retry",
	"dismiss",
	"retry-same",
	"open-attachment",
	"code-copy",
]);

// prefers-reduced-motion: no shimmer, no slide of the word, no fade of the reply. Read live.
const reduced = ref(false);
let reducedMql = null;
const onReducedChange = () => {
	reduced.value = !!(reducedMql && reducedMql.matches);
};
onMounted(() => {
	if (typeof window === "undefined" || typeof window.matchMedia !== "function") return;
	reducedMql = window.matchMedia("(prefers-reduced-motion: reduce)");
	onReducedChange();
	if (reducedMql && reducedMql.addEventListener)
		reducedMql.addEventListener("change", onReducedChange);
});
onBeforeUnmount(() => {
	if (reducedMql && reducedMql.removeEventListener)
		reducedMql.removeEventListener("change", onReducedChange);
});
// The reveal plays only when THIS row was seen working and then finished. A reply that arrives
// already settled (opening an old chat) has no animation.
const revealing = ref(false);
// Drop the reveal class (and its mask) once the sweep has played, so selection and hover are clean.
// Only the body's own animation counts (an animation inside the reply bubbles up here too);
// scoped styles add a hash to the keyframes name, so match its start.
function onRevealEnd(e) {
	if (e.target === e.currentTarget && String(e.animationName || "").startsWith("jv-reveal"))
		endReveal();
}
let revealTimer = null;
function endReveal() {
	if (revealTimer) clearTimeout(revealTimer);
	revealTimer = null;
	revealing.value = false;
}
// The row's action icons (copy, thumbs) stay hidden from the end of the turn until the text has
// finished appearing: the loader fading out, then the reveal sweep. Not under reduced motion.
const settling = computed(() => !reduced.value && (loaderLeaving.value || revealing.value));
// The word on screen: each new word waits until the current one has stayed 2s, and only the
// newest waiting word is kept (lib/wordGate.js).
const shownWord = ref(props.word);
const gate = createWordGate((w) => (shownWord.value = w), { minMs: WORD_MIN_MS });
watch(
	() => props.word,
	(w) => {
		if (props.working) gate.push(w);
	},
	{ immediate: true }
);
// When the turn ends the loader row fades out (0.3s) and only then does the reply fade in.
const loaderLeaving = ref(false);
let leaveTimer = null;
const showLoader = computed(() => props.working || loaderLeaving.value);
watch(
	() => props.working,
	(now, was) => {
		if (now) {
			if (leaveTimer) clearTimeout(leaveTimer);
			leaveTimer = null;
			loaderLeaving.value = false;
			endReveal();
			return;
		}
		if (!was) return;
		revealing.value = true;
		// A turn that ends with no text (an error) has no sweep to end: do not hold the icons for it.
		if (revealTimer) clearTimeout(revealTimer);
		revealTimer = setTimeout(endReveal, LOADER_FADE_MS + REVEAL_MS);
		gate.reset();
		if (reduced.value) return;
		loaderLeaving.value = true;
		leaveTimer = setTimeout(() => {
			loaderLeaving.value = false;
			leaveTimer = null;
		}, LOADER_FADE_MS);
	}
);
onBeforeUnmount(() => {
	if (leaveTimer) clearTimeout(leaveTimer);
	if (revealTimer) clearTimeout(revealTimer);
	gate.reset();
});

// When a consumer supplies #below-body it OWNS the whole post-body region
// (chat does — its activity/cards/metabar live there, byte-identical), so the
// built-in attachments + Copy trailer must yield to avoid double-rendering.
const slots = useSlots();
const hasBelowBody = computed(() => !!slots["below-body"]);
// The #notice slot has an outlet before and one after the body; the unused one takes a name no
// caller fills, so it renders nothing (a v-if would add a comment node to the row markup).
const noticeBefore = computed(() => (props.noticeAfterBody ? "notice-unused" : "notice"));
const noticeAfter = computed(() => (props.noticeAfterBody ? "notice" : "notice-unused"));

// Code blocks in the body (markdown.js ``copyCode``). The body is v-html, so a click is
// caught here, on the whole body. Wrap and expanded are kept per block (its position in
// the body) and put back after every html change: a streamed token replaces the whole
// body, and the DOM nodes with it.
const bodyEl = ref(null);
const codeState = {};

function codeBlocks() {
	return bodyEl.value ? Array.from(bodyEl.value.querySelectorAll(".jv-md-codeblock")) : [];
}

function setFlag(el, name, on) {
	if (on) el.setAttribute(name, "1");
	else el.removeAttribute(name);
}

// The fade at the right edge shows while more code lies off to the right.
function updateOverflow(block) {
	const pre = block.querySelector("pre");
	const more =
		!!pre &&
		!codeState[block.dataset.blockIndex]?.wrap &&
		pre.scrollWidth > pre.clientWidth + 1 &&
		pre.scrollLeft + pre.clientWidth < pre.scrollWidth - 1;
	setFlag(block, "data-overflow", more);
}

function applyBlock(block, index) {
	const st = codeState[index] || {};
	block.dataset.blockIndex = String(index);
	setFlag(block, "data-wrap", !!st.wrap);
	block.querySelector(".jv-code-wrap")?.setAttribute("aria-pressed", st.wrap ? "true" : "false");
	// Collapse only a settled block: not while the reply is still being written.
	const bar = block.querySelector(".jv-code-morebar");
	const settled = !!block.dataset.collapse && !props.working && !block.dataset.open;
	if (bar) bar.hidden = !settled;
	if (settled) {
		const expanded = !!st.expanded;
		if (expanded) block.removeAttribute("data-collapsed");
		else block.setAttribute("data-collapsed", block.dataset.collapse);
		const btn = bar.querySelector(".jv-code-more");
		btn.setAttribute("aria-expanded", expanded ? "true" : "false");
		btn.querySelector(".jv-code-more-label").textContent = expanded
			? "Show less"
			: `Show all ${block.dataset.lines} lines`;
	} else {
		block.removeAttribute("data-collapsed");
	}
	updateOverflow(block);
}

function applyCodeState() {
	codeBlocks().forEach(applyBlock);
}

watch(() => [props.html, props.working, showLoader.value], applyCodeState, { flush: "post" });
onMounted(applyCodeState);

function onBodyScroll(event) {
	const block = event.target?.closest?.(".jv-md-codeblock");
	if (block && event.target.matches?.("pre")) updateOverflow(block);
}

// What Copy puts on the clipboard: the code as written. A terminal's "$ " prompt is left out.
function codeCopyText(block) {
	const code = block.querySelector("pre code");
	if (!code) return "";
	const clone = code.cloneNode(true);
	clone.querySelectorAll(".jv-tp").forEach((el) => el.remove());
	return clone.textContent || "";
}

function onBodyClick(event) {
	const target = event.target;
	const toggle = target?.closest?.(".jv-code-wrap, .jv-code-more");
	if (toggle) {
		const block = toggle.closest(".jv-md-codeblock");
		const index = codeBlocks().indexOf(block);
		if (index < 0) return;
		event.preventDefault();
		const st = (codeState[index] = codeState[index] || {});
		if (toggle.classList.contains("jv-code-wrap")) st.wrap = !st.wrap;
		else st.expanded = !st.expanded;
		applyBlock(block, index);
		return;
	}
	const btn = target?.closest?.(".jv-code-copy");
	if (!btn) return;
	event.preventDefault();
	// An unfinished block (still streaming) cannot be copied yet.
	if (btn.getAttribute("aria-disabled") === "true") return;
	const block = btn.closest(".jv-md-codeblock");
	if (!block || !block.querySelector("pre code")) return;
	const label = btn.querySelector(".jv-code-copy-label");
	copyPlain(codeCopyText(block)).then((ok) => {
		// The title change is not read out, so the parent announces it in its own
		// live region (the chat's, shared with the reply Copy).
		emit("code-copy", ok);
		btn.classList.toggle("is-copied", ok);
		btn.title = ok ? "Copied" : "Copy failed";
		if (label) label.textContent = ok ? "Copied" : "Failed";
		setTimeout(() => {
			btn.classList.remove("is-copied");
			btn.title = "Copy";
			if (label) label.textContent = "Copy";
		}, 1500);
	});
}

// navigator.clipboard exists only on a secure page (https / localhost); over plain
// http fall back to a hidden textarea, as the message Copy does.
async function copyPlain(text) {
	try {
		if (navigator.clipboard && window.isSecureContext) {
			await navigator.clipboard.writeText(text);
			return true;
		}
	} catch (e) {
		/* fall back below */
	}
	try {
		const ta = document.createElement("textarea");
		ta.value = text;
		ta.setAttribute("readonly", "");
		ta.style.position = "fixed";
		ta.style.top = "-9999px";
		document.body.appendChild(ta);
		ta.select();
		ta.setSelectionRange(0, text.length);
		const ok = document.execCommand("copy");
		document.body.removeChild(ta);
		return ok;
	} catch (e) {
		return false;
	}
}

const quoted = computed(() =>
	props.quotes && !props.html ? splitQuote(props.text) : { quote: "", rest: props.text }
);
</script>

<style scoped>
/* The quoted part of a Reply (aerele/jarvis#2191), above the question. */
.jv-uquote {
	margin: 0 0 8px;
	position: relative;
	padding: 6px 10px 6px 13px;
	border-radius: 7px;
	background: var(--surface);
	color: var(--text-2);
	font-size: 13px;
	white-space: pre-line;
	display: -webkit-box;
	-webkit-line-clamp: 6;
	-webkit-box-orient: vertical;
	overflow: hidden;
}
/* The Jarvis brand bar (the mark's gradient), as on the Reply card. */
.jv-uquote::before {
	content: "";
	position: absolute;
	left: 0;
	top: 0;
	bottom: 0;
	width: 3px;
	border-radius: 3px 0 0 3px;
	background: var(--brand-grad, linear-gradient(135deg, #6e8bff, #8b5cf6));
}
/* per-message Copy/Edit bar — revealed on hover. Shared by BOTH variants:
   the assistant row moved in too, and ChatView's own copies of these rules
   were deleted with it, so this is now the single definition. */
.jv-msgbar {
	display: flex;
	align-items: center;
	gap: 3px;
	margin-top: 0;
	opacity: 0;
	transition: opacity 0.12s ease;
}
.jv-umsg:hover .jv-msgbar,
.jv-umsg .jv-msgbar:focus-within {
	opacity: 1;
}
/* A user message's hover row overlays the gap under the bubble instead of taking height, so the
   reply below sits 16px under the message (12-16 R2). Hidden, it ignores the pointer. */
.jv-umsg {
	position: relative;
}
.jv-umsg > .jv-msgbar {
	position: absolute;
	top: 100%;
	right: 0;
	z-index: 1;
}
.jv-umsg:not(:hover) > .jv-msgbar:not(:focus-within) {
	pointer-events: none;
}
.jv-msgtime {
	font-size: 11.5px;
	color: var(--text-3);
	padding: 0 3px;
	cursor: default;
	user-select: none;
}
.jv-msgbtn {
	display: flex;
	align-items: center;
	justify-content: center;
	width: 26px;
	height: 26px;
	border: none;
	background: transparent;
	border-radius: 6px;
	cursor: pointer;
	color: var(--text-3);
}
.jv-msgbtn:hover {
	background: var(--surface-2);
	color: var(--text);
}
.jv-msgbtn:focus-visible {
	outline: 2px solid var(--cta);
	outline-offset: 2px;
}
/* mobile layout (UX #12): inline styles win over class rules, so this
   overrides with !important, same as ChatView's other mobile overrides. */
@media (max-width: 640px) {
	.jv-ububble {
		max-width: 92% !important;
	}
}
/* touch devices can't hover, so always show per-message actions/timestamps */
@media (hover: none) {
	.jv-msgbar {
		opacity: 1 !important;
	}
}
/* artifact card (in the message) — generated/attached-image thumbnail.
   Shared with the not-yet-extracted assistant canvas loop in ChatView.vue
   (which also renders a caption span there), so only the rules this
   variant="bubble" markup uses (no caption) are duplicated here. */
.jv-img-artifact {
	display: block;
	position: relative;
	margin-top: 12px;
	padding: 0;
	border: 1px solid var(--border);
	border-radius: 12px;
	background: var(--surface-1);
	cursor: zoom-in;
	overflow: hidden;
	max-width: 380px;
	line-height: 0;
}
.jv-img-artifact:hover {
	border-color: var(--border-2);
}
.jv-img-artifact img {
	display: block;
	width: 100%;
	max-height: 320px;
	object-fit: cover;
}

/* non-image attachment (a support agent's PDF / log file) — a download chip
   rather than a thumbnail. Plain scoped rules, not :deep(): unlike the Copy
   bar above, this markup is only ever this component's own (both variants
   render it), so it always carries this scope id. */
.jv-file-chip {
	display: inline-flex;
	align-items: center;
	gap: 6px;
	max-width: 100%;
	margin-top: 8px;
	padding: 6px 11px;
	border: 1px solid var(--border);
	border-radius: 10px;
	background: var(--surface-2);
	color: var(--link);
	font-size: 12.5px;
	line-height: 1.3;
	text-decoration: none;
	overflow-wrap: anywhere;
}
.jv-file-chip:hover {
	text-decoration: underline;
}
.jv-file-clip {
	flex: 0 0 auto;
	width: 14px;
	height: 14px;
}
/* The chat's reply: no box, just the steps line and the text on the page. Cards sit under it.
   The in-flight placeholder is a thread row of this same component. */
.jv-reply-box {
	min-width: 0;
	padding: 4px 0 0;
	border-radius: 0;
	background: transparent;
	border: 0;
}
.jv-reply-plain {
	min-width: 0;
	padding: 2px 0 0;
}
.jv-reply-plain + .jv-reply-notice:has(> *),
.jv-reply-box + .jv-reply-notice:has(> *) {
	margin-top: 10px;
}

/* ===== C-20: the loader row and the reply reveal ===== */
.jv-live-row {
	display: flex;
	align-items: center;
	gap: 10px;
	min-height: 24px;
}
.jv-live-av {
	display: inline-flex;
	flex: none;
}
.jv-live-wordbox {
	position: relative;
	display: inline-flex;
	min-width: 0;
}
.jv-live-word {
	display: inline-block;
	font-size: 14px;
	font-weight: 500;
	line-height: 24px;
	color: var(--text-3);
	white-space: nowrap;
}
.jv-live-shimmer {
	background: linear-gradient(
		90deg,
		var(--text-3) 0 38%,
		var(--text) 50%,
		var(--text-3) 62% 100%
	);
	background-size: 220% 100%;
	background-position: 100% 0;
	-webkit-background-clip: text;
	background-clip: text;
	-webkit-text-fill-color: transparent;
	color: transparent;
	animation: jv-live-shimmer 1.6s ease-in-out infinite;
}
@keyframes jv-live-shimmer {
	from {
		background-position: 100% 0;
	}
	to {
		background-position: -120% 0;
	}
}
/* Cross-fade: the new word fades in while the old one fades out on top of it. */
.jv-live-word-enter-active,
.jv-live-word-leave-active {
	transition: opacity 0.35s ease, transform 0.35s ease;
}
.jv-live-word-leave-active {
	position: absolute;
	left: 0;
	top: 0;
}
.jv-live-word-enter-from {
	opacity: 0;
	transform: translateY(5px);
}
.jv-live-word-leave-to {
	opacity: 0;
	transform: translateY(-5px);
}
.jv-live-row {
	transition: opacity 0.14s ease;
}
.jv-live-row.jv-live-out {
	opacity: 0;
}
/* The action icons wait for the text: hidden while the loader leaves and the sweep plays,
   then they fade in. */
.jv-amsg :deep(.jv-metabar) {
	transition: opacity 0.15s ease;
}
.jv-amsg.jv-settling :deep(.jv-metabar) {
	opacity: 0;
	transition: none;
	pointer-events: none !important;
}
/* The whole reply sweeps in from the top-left (fix 10); the mask is dropped on animationend. */
.jv-reveal {
	-webkit-mask-image: linear-gradient(
		135deg,
		#000 0%,
		#000 42%,
		transparent 58%,
		transparent 100%
	);
	mask-image: linear-gradient(135deg, #000 0%, #000 42%, transparent 58%, transparent 100%);
	-webkit-mask-size: 260% 260%;
	mask-size: 260% 260%;
	-webkit-mask-repeat: no-repeat;
	mask-repeat: no-repeat;
	animation: jv-reveal 0.6s cubic-bezier(0.25, 0.1, 0.25, 1) both;
}
@keyframes jv-reveal {
	from {
		-webkit-mask-position: 100% 100%;
		mask-position: 100% 100%;
		filter: blur(0.8px);
	}
	to {
		-webkit-mask-position: 0 0;
		mask-position: 0 0;
		filter: none;
	}
}
@media (prefers-reduced-motion: reduce) {
	.jv-live-shimmer,
	.jv-reveal {
		animation: none;
	}
	.jv-live-word-enter-active,
	.jv-live-word-leave-active,
	.jv-live-row {
		transition: none;
	}
	.jv-live-word-leave-to,
	.jv-live-word-enter-from,
	.jv-live-row.jv-live-out {
		transform: none;
	}
}

/* ===== variant="row" identity line (support-agent name + role + time) ===== */
/* Chat's assistant renders no identity line (passes no `sender`). */
.jv-msg-who {
	display: flex;
	align-items: baseline;
	gap: 8px;
	margin-bottom: 4px;
}
.jv-msg-name {
	font-size: 13px;
	font-weight: 600;
	color: var(--text);
}
.jv-msg-role {
	font-size: 11.5px;
	color: var(--text-2);
}
.jv-msg-when {
	font-size: 11px;
	color: var(--text-3);
}

/* ===== variant="row" chrome: hover Copy bar + image artifacts ===== */
/* These style BOTH this component's own row markup AND chat's slotted
   #below-body content (its metabar Copy bar + canvas thumbnails), which carry
   the PARENT's scope id — so :deep() under the row wrapper is mandatory (a
   plain scoped rule would stamp data-v-<message> and miss the parent-scoped
   nodes). The originals were deleted from ChatView.vue; this is their only
   home now. The bubble variant keeps its own plain copies above. */
.jv-amsg {
	position: relative;
}
.jv-amsg :deep(.jv-msgbar) {
	display: flex;
	align-items: center;
	gap: 3px;
	margin-top: 0;
	opacity: 0;
	transition: opacity 0.12s ease;
}
.jv-amsg:hover :deep(.jv-msgbar),
.jv-amsg :deep(.jv-msgbar:focus-within) {
	opacity: 1;
}
.jv-amsg :deep(.jv-msgtime) {
	font-size: 11.5px;
	color: var(--text-3);
	padding: 0 3px;
	cursor: default;
	user-select: none;
}
.jv-amsg :deep(.jv-msgbtn) {
	display: flex;
	align-items: center;
	justify-content: center;
	width: 26px;
	height: 26px;
	border: none;
	background: transparent;
	border-radius: 6px;
	cursor: pointer;
	color: var(--text-3);
}
.jv-amsg :deep(.jv-msgbtn:hover) {
	background: var(--surface-2);
	color: var(--text);
}
.jv-amsg :deep(.jv-msgbtn:focus-visible) {
	outline: 2px solid var(--cta);
	outline-offset: 2px;
}
/* touch devices can't hover, so always show the Copy bar */
@media (hover: none) {
	.jv-amsg :deep(.jv-msgbar) {
		opacity: 1 !important;
	}
}
.jv-amsg :deep(.jv-img-artifact) {
	display: block;
	position: relative;
	margin-top: 12px;
	padding: 0;
	border: 1px solid var(--border);
	border-radius: 12px;
	background: var(--surface-1);
	cursor: zoom-in;
	overflow: hidden;
	max-width: 380px;
	line-height: 0;
}
.jv-amsg :deep(.jv-img-artifact:hover) {
	border-color: var(--border-2);
}
.jv-amsg :deep(.jv-img-artifact img) {
	display: block;
	width: 100%;
	max-height: 320px;
	object-fit: cover;
}
.jv-amsg :deep(.jv-img-artifact-cap) {
	display: flex;
	align-items: center;
	gap: 6px;
	padding: 7px 10px;
	font-family: inherit;
	font-size: 11.5px;
	line-height: 1.3;
	color: var(--text-3);
	background: var(--surface);
	border-top: 1px solid var(--border);
}

/* ===== variant="row" body: markdown (bodyClass="jv-md") ===== */
/* Moved verbatim from ChatView.vue's scoped <style> (the assistant markdown
   body), rewriting the prefix `.jv-md` → `.jv-md-body.jv-md` so it applies
   only to a markdown body. The body is v-html, so its children carry no scope
   id → :deep() is mandatory (a plain scoped selector would match nothing).
   Narrow-window resilience: min-width:0 lets the flex child shrink; wide
   content (code) scrolls INSIDE its own <pre> box, tables INSIDE their
   .jv-md-tablewrap (see below — the <table> itself stays display:table so
   its column layout keeps working; only the wrapper scrolls). */
.jv-md-body.jv-md {
	min-width: 0;
	max-width: 100%;
	overflow-wrap: anywhere;
}
.jv-md-body.jv-md :deep(pre) {
	max-width: 100%;
	overflow-x: auto;
}
.jv-md-body.jv-md :deep(img) {
	max-width: 100%;
	height: auto;
}
.jv-md-body.jv-md :deep(.jv-mermaid) {
	position: relative;
	margin: 8px 0 12px;
	text-align: center;
	overflow-x: auto;
}
.jv-md-body.jv-md :deep(.jv-mermaid svg) {
	max-width: 100%;
	height: auto;
}
/* skeleton shimmer while a chart hasn't rendered to SVG yet (no data-rendered) —
   hides the raw mermaid source so the user never sees the markup flash. */
.jv-md-body.jv-md :deep(.jv-mermaid:not([data-rendered])) {
	min-height: 196px;
	color: transparent !important;
	user-select: none;
	overflow: hidden;
	border-radius: 10px;
	border: 1px solid var(--border);
	background: var(--surface-1);
}
.jv-md-body.jv-md :deep(.jv-mermaid:not([data-rendered])) * {
	color: transparent !important;
}
.jv-md-body.jv-md :deep(.jv-mermaid:not([data-rendered]))::after {
	content: "";
	position: absolute;
	inset: 0;
	background: linear-gradient(100deg, transparent 20%, var(--surface-2) 50%, transparent 80%);
	background-size: 220% 100%;
	animation: jv-shimmer 1.25s ease-in-out infinite;
}
/* jv-shimmer keyframe moved here with its only consumer (the mermaid skeleton
   ::after above) — Vue scopes @keyframes names, so the keyframe and the
   `animation:` that references it MUST share one scoped block. */
@keyframes jv-shimmer {
	0% {
		background-position: 180% 0;
	}
	100% {
		background-position: -180% 0;
	}
}
.jv-md-body.jv-md :deep(.jv-chart-dl) {
	position: absolute;
	top: 6px;
	right: 6px;
	width: 26px;
	height: 26px;
	display: inline-flex;
	align-items: center;
	justify-content: center;
	padding: 0;
	background: var(--surface);
	color: var(--text-3);
	border: 1px solid var(--border);
	border-radius: 6px;
	cursor: pointer;
	opacity: 0;
	transition: opacity 0.12s, color 0.12s, background 0.12s;
}
.jv-md-body.jv-md :deep(.jv-mermaid:hover .jv-chart-dl) {
	opacity: 1;
}
.jv-md-body.jv-md :deep(.jv-chart-dl:hover) {
	color: var(--text);
	background: var(--surface-1);
	border-color: var(--border-2);
}
/* ===== code blocks (markdown.js ``copyCode``): header + numbered, highlighted body =====
   Sizes from the 12-19 canvas: code 13 px on a 21 px line (13 x 1.618), header 40,
   padding 16, gutter 40, collapse above 24 lines to 15 (15 x 1.618 = 24). */
.jv-md-body.jv-md {
	--jv-code-kw: #6d28d9;
	--jv-code-str: #9a5b0b;
	--jv-code-com: var(--text-3);
	--jv-code-add: #15803d;
	--jv-code-del: #b91c1c;
}
html[data-theme="dark"] .jv-md-body.jv-md {
	--jv-code-kw: #c4b5fd;
	--jv-code-str: #e3b341;
	--jv-code-com: #9090a0;
	--jv-code-add: #4ade80;
	--jv-code-del: #fca5a5;
}
.jv-md-body.jv-md :deep([hidden]) {
	display: none !important;
}
.jv-md-body.jv-md :deep(.jv-md-codeblock) {
	position: relative;
	margin: 6px 0 12px;
	border: 1px solid var(--border-2);
	border-radius: 10px;
	background: var(--surface-1);
	overflow: hidden;
}
.jv-md-body.jv-md :deep(.jv-code-head) {
	display: flex;
	align-items: center;
	justify-content: space-between;
	gap: 8px;
	height: 40px;
	padding: 0 8px 0 16px;
	border-bottom: 1px solid var(--border);
	box-sizing: border-box;
	font-size: 13px;
	line-height: 1.2;
}
.jv-md-body.jv-md :deep(.jv-code-left) {
	display: flex;
	align-items: center;
	flex: 1;
	min-width: 0;
}
.jv-md-body.jv-md :deep(.jv-code-right) {
	display: flex;
	align-items: center;
	gap: 2px;
	flex: none;
}
.jv-md-body.jv-md :deep(.jv-code-path) {
	display: flex;
	align-items: center;
	gap: 8px;
	min-width: 0;
}
.jv-md-body.jv-md :deep(.jv-code-path svg),
.jv-md-body.jv-md :deep(.jv-code-term svg) {
	flex: none;
	color: var(--text-3);
}
.jv-md-body.jv-md :deep(.jv-code-name) {
	display: flex;
	min-width: 0;
}
.jv-md-body.jv-md :deep(.jv-code-dir) {
	flex: 0 1 auto;
	min-width: 0;
	overflow: hidden;
	text-overflow: ellipsis;
	white-space: nowrap;
	color: var(--text-3);
}
.jv-md-body.jv-md :deep(.jv-code-file) {
	flex: none;
	white-space: nowrap;
	color: var(--text);
	font-weight: 500;
}
.jv-md-body.jv-md :deep(.jv-code-term) {
	display: flex;
	align-items: center;
	gap: 8px;
	color: var(--text-2);
}
.jv-md-body.jv-md :deep(.jv-code-lang) {
	margin-right: 6px;
	padding: 2px 6px;
	border-radius: 4px;
	background: var(--surface-3);
	color: var(--text-2);
	font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
	font-size: 12px;
	line-height: 1.3;
}
.jv-md-body.jv-md :deep(.jv-code-copy),
.jv-md-body.jv-md :deep(.jv-code-wrap) {
	display: inline-flex;
	align-items: center;
	gap: 6px;
	height: 28px;
	padding: 0 8px;
	border: 0;
	border-radius: 6px;
	background: transparent;
	color: var(--text-3);
	font-family: inherit;
	font-size: 12.5px;
	cursor: pointer;
	transition: color 0.12s, background 0.12s;
}
.jv-md-body.jv-md :deep(.jv-code-copy:hover),
.jv-md-body.jv-md :deep(.jv-code-wrap:hover),
.jv-md-body.jv-md :deep(.jv-code-wrap[aria-pressed="true"]) {
	color: var(--text);
	background: var(--surface-2);
}
.jv-md-body.jv-md :deep(.jv-code-copy:focus-visible),
.jv-md-body.jv-md :deep(.jv-code-wrap:focus-visible),
.jv-md-body.jv-md :deep(.jv-code-more:focus-visible) {
	outline: 2px solid var(--cta);
	outline-offset: 1px;
}
.jv-md-body.jv-md :deep(.jv-code-copy.is-copied) {
	color: var(--green);
}
.jv-md-body.jv-md :deep(.jv-code-copy[aria-disabled="true"]) {
	opacity: 0.45;
	cursor: default;
}
.jv-md-body.jv-md :deep(.jv-code-copy[aria-disabled="true"]:hover) {
	color: var(--text-3);
	background: transparent;
}
.jv-md-body.jv-md :deep(.jv-code-body) {
	position: relative;
}
.jv-md-body.jv-md :deep(.jv-md-codeblock .jv-md-pre) {
	margin: 0;
	padding: 8px 0;
	background: transparent;
	border: 0;
	border-radius: 0;
	overflow-x: auto;
	overflow-y: hidden;
}
.jv-md-body.jv-md :deep(.jv-md-codeblock .jv-md-pre code) {
	display: block;
	width: max-content;
	min-width: 100%;
	font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
	font-size: 13px;
	line-height: 21px;
	color: var(--text);
	white-space: pre;
}
.jv-md-body.jv-md :deep(.jv-l) {
	display: block;
	min-height: 21px;
	padding: 0 16px;
}
/* line numbers: only on a block of 2+ lines; they stay put while the code scrolls */
.jv-md-body.jv-md :deep(.jv-code[data-numbered] .jv-l) {
	padding-left: 0;
}
.jv-md-body.jv-md :deep(.jv-code[data-numbered] .jv-l::before) {
	content: attr(data-n);
	position: sticky;
	left: 0;
	display: inline-block;
	box-sizing: border-box;
	width: 40px;
	padding-right: 16px;
	background: var(--surface-1);
	color: var(--text-3);
	text-align: right;
	user-select: none;
}
.jv-md-body.jv-md :deep(.jv-code[data-wrap] .jv-md-pre code) {
	width: auto;
	white-space: pre-wrap;
	word-break: break-all;
}
.jv-md-body.jv-md :deep(.jv-code[data-wrap] .jv-md-pre) {
	overflow-x: hidden;
}
.jv-md-body.jv-md :deep(.jv-code[data-wrap][data-numbered] .jv-l) {
	padding-left: 40px;
	text-indent: -40px;
}
.jv-md-body.jv-md :deep(.jv-code[data-wrap][data-numbered] .jv-l::before) {
	position: static;
	text-indent: 0;
}
/* syntax colours: keyword, string, comment, function name. No blue. */
.jv-md-body.jv-md :deep(.jv-tk-kw) {
	color: var(--jv-code-kw);
}
.jv-md-body.jv-md :deep(.jv-tk-str) {
	color: var(--jv-code-str);
}
.jv-md-body.jv-md :deep(.jv-tk-com) {
	color: var(--jv-code-com);
	font-style: italic;
}
.jv-md-body.jv-md :deep(.jv-tk-fn) {
	color: var(--text);
	font-weight: 600;
}
/* diff body: old and new line numbers, a sign column, tinted rows */
.jv-md-body.jv-md :deep(.jv-code[data-kind="diff"] .jv-l) {
	padding: 0;
}
.jv-md-body.jv-md :deep(.jv-dn) {
	display: inline-block;
	box-sizing: border-box;
	width: 40px;
	padding-right: 8px;
	color: var(--text-3);
	font-style: normal;
	text-align: right;
	user-select: none;
}
.jv-md-body.jv-md :deep(.jv-dn::before) {
	content: attr(data-n);
}
.jv-md-body.jv-md :deep(.jv-ds) {
	display: inline-block;
	width: 16px;
	color: var(--text-3);
	font-weight: 600;
}
.jv-md-body.jv-md :deep(.jv-df-add) {
	background: var(--green-bg);
}
.jv-md-body.jv-md :deep(.jv-df-add .jv-ds) {
	color: var(--jv-code-add);
}
.jv-md-body.jv-md :deep(.jv-df-del) {
	background: var(--red-bg);
}
.jv-md-body.jv-md :deep(.jv-df-del .jv-ds) {
	color: var(--jv-code-del);
}
.jv-md-body.jv-md :deep(.jv-code[data-kind="diff"] .jv-df-hunk) {
	margin-bottom: 4px;
	padding: 4px 16px;
	background: var(--surface-2);
	color: var(--text-3);
}
.jv-md-body.jv-md :deep(.jv-df-meta) {
	display: none;
}
.jv-md-body.jv-md :deep(.jv-code[data-kind="diff"] .jv-df-note) {
	padding-left: 96px;
	color: var(--text-3);
}
/* terminal body */
.jv-md-body.jv-md :deep(.jv-tp) {
	color: var(--text-3);
	user-select: none;
}
/* the unfinished block of a reply still being written */
.jv-md-body.jv-md :deep(.jv-code-caret) {
	display: inline-block;
	width: 8px;
	height: 16px;
	margin-left: 1px;
	vertical-align: text-bottom;
	background: var(--text);
}
/* fades: right edge while code scrolls sideways, bottom (top for a terminal) while collapsed */
.jv-md-body.jv-md :deep(.jv-code-fadex),
.jv-md-body.jv-md :deep(.jv-code-fadey) {
	display: none;
	position: absolute;
	pointer-events: none;
}
.jv-md-body.jv-md :deep(.jv-code-fadex) {
	top: 0;
	right: 0;
	bottom: 0;
	width: 48px;
	background: linear-gradient(90deg, transparent, var(--surface-1));
}
.jv-md-body.jv-md :deep(.jv-code[data-overflow] .jv-code-fadex) {
	display: block;
}
.jv-md-body.jv-md :deep(.jv-code-fadey) {
	left: 0;
	right: 0;
	height: 64px;
}
.jv-md-body.jv-md :deep(.jv-code[data-collapsed="head"] .jv-code-fadey) {
	display: block;
	bottom: 0;
	background: linear-gradient(180deg, transparent, var(--surface-1) 80%);
}
.jv-md-body.jv-md :deep(.jv-code[data-collapsed="tail"] .jv-code-fadey) {
	display: block;
	top: 0;
	background: linear-gradient(0deg, transparent, var(--surface-1) 80%);
}
.jv-md-body.jv-md :deep(.jv-code[data-collapsed="head"] .jv-l:nth-child(n + 16)),
.jv-md-body.jv-md :deep(.jv-code[data-collapsed="tail"] .jv-l:nth-last-child(n + 16)) {
	display: none;
}
.jv-md-body.jv-md :deep(.jv-code-morebar) {
	display: flex;
	justify-content: center;
	padding: 0 0 8px;
	background: var(--surface-1);
}
.jv-md-body.jv-md :deep(.jv-code[data-collapse="tail"] .jv-code-morebar) {
	padding: 8px 0 0;
}
.jv-md-body.jv-md :deep(.jv-code-more) {
	display: inline-flex;
	align-items: center;
	gap: 6px;
	height: 28px;
	padding: 0 12px;
	border: 1px solid var(--border-2);
	border-radius: 99px;
	background: var(--surface);
	color: var(--text-2);
	font-family: inherit;
	font-size: 12.5px;
	cursor: pointer;
}
.jv-md-body.jv-md :deep(.jv-code-more:hover) {
	color: var(--text);
	background: var(--surface-2);
}
.jv-md-body.jv-md :deep(.jv-code-more[aria-expanded="true"] svg) {
	transform: rotate(180deg);
}
/* file and GitHub chips: `overdue.py:12`, a blob link, a pull request link */
.jv-md-body.jv-md.jv-md :deep(.jv-fchip),
.jv-md-body.jv-md.jv-md :deep(.jv-ghchip) {
	display: inline-flex;
	align-items: center;
	gap: 4px;
	padding: 1px 6px;
	border: 1px solid var(--border);
	border-radius: 5px;
	background: var(--surface-2);
	color: var(--text);
	font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
	font-size: 12.5px;
	font-weight: 400;
	text-decoration: none;
	white-space: nowrap;
	vertical-align: 1px;
}
.jv-md-body.jv-md.jv-md :deep(.jv-ghchip) {
	font-family: inherit;
}
.jv-md-body.jv-md.jv-md :deep(.jv-fchip::before),
.jv-md-body.jv-md.jv-md :deep(.jv-ghchip::before) {
	content: "";
	flex: none;
	width: 12px;
	height: 12px;
	background: var(--text-3);
	-webkit-mask: var(--jv-chip-icon) center / contain no-repeat;
	mask: var(--jv-chip-icon) center / contain no-repeat;
}
.jv-md-body.jv-md.jv-md :deep(.jv-fchip) {
	--jv-chip-icon: url("data:image/svg+xml;utf8,<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='none' stroke='black' stroke-width='1.7' stroke-linecap='round' stroke-linejoin='round'><path d='M14 3H6a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V9z'/><path d='M14 3v6h6'/></svg>");
}
.jv-md-body.jv-md.jv-md :deep(.jv-ghchip) {
	--jv-chip-icon: url("data:image/svg+xml;utf8,<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='none' stroke='black' stroke-width='1.7' stroke-linecap='round' stroke-linejoin='round'><circle cx='6' cy='6' r='2.5'/><circle cx='6' cy='18' r='2.5'/><circle cx='18' cy='18' r='2.5'/><path d='M6 8.5v7'/><path d='M18 15.5V9a3 3 0 0 0-3-3h-4'/></svg>");
}
.jv-md-body.jv-md.jv-md :deep(.jv-fchip-line) {
	color: var(--text-3);
	/* sit flush after the name: the chip's 4px gap is for the icon */
	margin-left: -4px;
}
/* markdown content → the imported design's table look */
.jv-md-body.jv-md :deep(.jv-md-p) {
	margin: 0 0 10px;
}
.jv-md-body.jv-md :deep(.jv-md-p:last-child) {
	margin-bottom: 0;
}
.jv-md-body.jv-md :deep(.jv-md-h) {
	margin: 14px 0 6px;
	font-weight: 600;
	color: var(--text);
}
.jv-md-body.jv-md :deep(h3.jv-md-h) {
	font-size: 15px;
}
.jv-md-body.jv-md :deep(h4.jv-md-h) {
	font-size: 14px;
}
.jv-md-body.jv-md :deep(h5.jv-md-h),
.jv-md-body.jv-md :deep(h6.jv-md-h) {
	font-size: 13px;
}
.jv-md-body.jv-md :deep(.jv-md-h:first-child) {
	margin-top: 0;
}
.jv-md-body.jv-md :deep(.jv-md-list) {
	margin: 0 0 10px;
	padding-left: 20px;
}
.jv-md-body.jv-md :deep(.jv-md-list li) {
	margin: 2px 0;
}
.jv-md-body.jv-md :deep(.jv-md-code) {
	background: var(--surface-2);
	padding: 1px 5px;
	border-radius: 4px;
	font-size: 12px;
	font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
	overflow-wrap: anywhere;
}
.jv-md-body.jv-md :deep(.jv-md-list .jv-md-list) {
	margin: 2px 0;
}
.jv-md-body.jv-md :deep(.jv-md-quote) {
	margin: 0 0 10px;
	padding: 2px 0 2px 12px;
	border-left: 3px solid var(--border-2);
	color: var(--text-2);
}
.jv-md-body.jv-md :deep(del) {
	opacity: 0.65;
}
.jv-md-body.jv-md :deep(.jv-md-link) {
	color: var(--cta);
	text-decoration: none;
	font-weight: 500;
}
/* Record links (auto-linked document IDs and /app/ links): ONE style in prose and in tables
   (C-19 option B). Plain markdown links keep the rule above. */
.jv-md-body.jv-md :deep(.jv-doclink),
.jv-md-body.jv-md :deep(.jv-md-link[href^="/app/"]) {
	color: var(--cta);
	text-decoration: none;
	font-weight: 500;
	border-bottom: 1px dashed color-mix(in srgb, var(--cta) 40%, transparent);
	cursor: pointer;
	transition: border-color 0.12s;
}
.jv-md-body.jv-md :deep(.jv-doclink:hover),
.jv-md-body.jv-md :deep(.jv-md-link[href^="/app/"]:hover) {
	border-bottom-color: var(--cta);
}
/* Scroll container: `.jv-md-table` itself stays a normal `display: table` box
   (default) so its own auto column-layout algorithm runs and stretches to
   fill `width: 100%` when the content is narrow. `display: block` on the
   <table> element used to be set here instead, which breaks that algorithm —
   the CSS anonymous-table fixup wraps the (still table-internal) thead/tbody
   in an inner anonymous table box that ignores the outer element's width and
   shrink-wraps to content: wide content still scrolled fine (the outer box
   itself carried overflow-x:auto), but content narrower than the message
   never stretched to use the available width, so columns read as cramped
   with dead space beside them. overflow-x here (not on the table) scrolls a
   too-wide table horizontally
   inside the bubble/row instead of blowing out its width; overflow-y stays
   hidden so the rounded corners survive the scroll. */
.jv-md-body.jv-md :deep(.jv-md-tablewrap) {
	max-width: 100%;
	background: var(--surface);
	border: 1px solid var(--border-2);
	border-radius: 10px;
	overflow-x: auto;
	overflow-y: hidden;
	margin: 4px 0 10px;
}
.jv-md-body.jv-md :deep(.jv-md-table) {
	width: 100%;
	border-collapse: collapse;
	font-size: 12.5px;
}
.jv-md-body.jv-md :deep(.jv-md-table th),
.jv-md-body.jv-md :deep(.jv-md-table td) {
	padding: 9px 13px;
}
/* The body above sets overflow-wrap:anywhere (right for prose), and the cells inherit it. That
   lets the auto table layout shrink a column below its longest word, so numbers and header
   words broke mid-word ("2,36,0/00", "Amoun/t"). Cells wrap only at spaces; a too-wide table
   scrolls sideways in .jv-md-tablewrap. */
.jv-md-body.jv-md :deep(.jv-md-table th),
.jv-md-body.jv-md :deep(.jv-md-table td) {
	overflow-wrap: normal;
	word-break: normal;
	hyphens: manual;
	font-variant-numeric: tabular-nums;
}
.jv-md-body.jv-md :deep(.jv-md-table .jv-md-nw) {
	white-space: nowrap;
}
.jv-md-body.jv-md :deep(.jv-md-table th) {
	font-weight: 500;
	color: var(--text-3);
	background: color-mix(in srgb, var(--surface-2) 50%, var(--surface));
	border-bottom: 1px solid var(--border-2);
}
.jv-md-body.jv-md :deep(.jv-md-table td) {
	border-bottom: 1px solid var(--border);
	color: var(--text);
	font-variant-numeric: tabular-nums;
}
/* Status cells: a 6px dot before the word. */
.jv-md-body.jv-md :deep(.jv-md-status) {
	display: inline-flex;
	align-items: center;
	gap: 6px;
	color: var(--text-3);
}
.jv-md-body.jv-md :deep(.jv-md-status)::before {
	content: "";
	width: 6px;
	height: 6px;
	border-radius: 50%;
	background: currentColor;
	flex: 0 0 auto;
}
.jv-md-body.jv-md :deep(.jv-md-status-warn) {
	color: var(--amber);
}
.jv-md-body.jv-md :deep(.jv-md-status-ok) {
	color: var(--green);
}
.jv-md-body.jv-md :deep(.jv-md-table tr:last-child td) {
	border-bottom: 0;
}
/* Phone: cells keep their words on one line and the table scrolls sideways in its box,
   instead of squeezing every column to a letter or two. */
@media (max-width: 640px) {
	.jv-md-body.jv-md :deep(.jv-md-table th),
	.jv-md-body.jv-md :deep(.jv-md-table td) {
		white-space: nowrap;
	}
}
/* honor reduced-motion on the markdown body (moved from ChatView's shared
   reduced-motion block). */
@media (prefers-reduced-motion: reduce) {
	.jv-md-body.jv-md :deep(.jv-mermaid:not([data-rendered]))::after {
		animation: none;
	}
}

/* ===== variant="row" body: bare Helpdesk HTML (bodyClass="jv-html") ===== */
/* Support ticket bodies are raw email HTML, NOT run through the markdown
   pipeline, so they have none of the jv-md-* classes. Tailwind's preflight
   strips element defaults (list bullets, link underline, table borders), so
   restore them at the element level here. */
/* Mirrors the .jv-md base rule deliberately: email HTML carries long unbroken
   strings (tracking URLs, order ids) that would otherwise push the row wide. */
.jv-md-body.jv-html {
	min-width: 0;
	max-width: 100%;
	overflow-wrap: anywhere;
}
.jv-md-body.jv-html :deep(p) {
	margin: 0 0 10px;
}
.jv-md-body.jv-html :deep(ul),
.jv-md-body.jv-html :deep(ol) {
	margin: 0 0 10px;
	padding-left: 22px;
	list-style: revert;
}
.jv-md-body.jv-html :deep(li) {
	margin: 2px 0;
}
.jv-md-body.jv-html :deep(a) {
	color: var(--link);
	text-decoration: underline;
}
/* display:block is load-bearing, not cosmetic: overflow does not scroll a
   display:table box, so without it a wide email table blows out the row
   instead of scrolling inside it. Unlike the .jv-md markdown table, raw
   email HTML arrives with no wrapper div to scroll instead — this <table>
   IS its own scroll container, so it keeps display:block here even though
   the .jv-md twin no longer does (that one scrolls via .jv-md-tablewrap and
   needs display:table to keep its column-layout algorithm intact). */
.jv-md-body.jv-html :deep(table) {
	display: block;
	max-width: 100%;
	overflow-x: auto;
	border-collapse: collapse;
}
.jv-md-body.jv-html :deep(th),
.jv-md-body.jv-html :deep(td) {
	padding: 8px 12px;
	border: 1px solid var(--border);
}
.jv-md-body.jv-html :deep(blockquote) {
	margin: 0 0 10px;
	padding: 2px 0 2px 12px;
	border-left: 3px solid var(--border-2);
	color: var(--text-2);
}
.jv-md-body.jv-html :deep(img) {
	max-width: 100%;
	height: auto;
}
.jv-md-body.jv-html :deep(pre) {
	overflow: auto;
}
</style>
