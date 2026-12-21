<template>
	<div class="jv-askwrap">
		<!-- Answered: one 40 px line (question + answers); opens to a read-only list. -->
		<div v-if="answered" class="jv-ask-done">
			<button
				type="button"
				class="jv-ask-fold"
				:aria-expanded="open"
				:disabled="skipped"
				@click="open = !open"
			>
				<span class="jv-ask-foldtick" v-html="ICON.check16" />
				<span class="jv-ask-foldtxt"
					><b>{{ skipped ? "Skipped" : "Answered" }}</b
					><template v-if="foldText"> · {{ foldText }}</template></span
				>
				<span
					v-if="!skipped"
					class="jv-ask-foldchev"
					:class="{ open }"
					v-html="ICON.chev"
				/>
			</button>
			<div v-if="open && !skipped" class="jv-ask jv-ask--narrow jv-ask--summary">
				<div class="jv-ask-head">
					<span class="jv-ask-hicon jv-ask-hicon--ok" v-html="ICON.check16" />
					<span class="jv-ask-title">Your answers</span>
					<span class="jv-ask-meta">Sent</span>
				</div>
				<div class="jv-ask-body jv-ask-sumlist">
					<div v-for="(r, ri) in summaryRows" :key="ri">
						<div class="jv-ask-sumq">{{ r.q }}</div>
						<div class="jv-ask-suma" :class="{ none: !r.a }">
							{{ r.a || "Not answered" }}
						</div>
					</div>
				</div>
			</div>
		</div>
		<div
			v-else
			class="jv-ask"
			:class="{ 'jv-ask--form': isForm, 'jv-ask--narrow': !wide, 'jv-ask--rows': oneTap }"
			tabindex="-1"
			@keydown="onKey"
		>
			<div class="jv-ask-head">
				<span class="jv-ask-hicon" v-html="oneTap ? ICON.help : ICON.form" />
				<span class="jv-ask-title">{{ headerTitle }}</span>
				<span v-if="isForm && hasRequired" class="jv-ask-meta"
					><span class="jv-ask-star">*</span> Required</span
				>
				<span v-else-if="!isForm && !oneTap && questions.length > 1" class="jv-ask-meta"
					>{{ answeredCount }} of {{ questions.length }} answered</span
				>
			</div>
			<div class="jv-ask-body">
				<!-- one choice question: a tap on a row answers it -->
				<div v-if="oneTap" class="jv-ask-rows">
					<button
						v-for="(opt, oi) in choiceOptions(questions[0])"
						:key="oi"
						type="button"
						class="jv-ask-opt jv-ask-row"
						:class="{ on: isPicked(0, opt) }"
						@click="pickOne(0, opt)"
					>
						<span class="jv-ask-key">{{ oi + 1 }}</span
						>{{ opt }}
					</button>
				</div>
				<div v-else :class="isForm ? 'jv-ask-grid' : 'jv-ask-stack'">
					<div
						v-for="cell in cells"
						:key="cell.items[0]"
						class="jv-ask-cell"
						:class="{ pair: cell.items.length > 1 }"
					>
						<div v-for="qi in cell.items" :key="qi" class="jv-ask-q">
							<div class="jv-ask-qrow">
								<div class="jv-ask-qt">
									<span class="jv-ask-qtext">{{ questions[qi].q }}</span
									><span
										v-if="isForm && !questions[qi].optional"
										class="jv-ask-star"
										>&nbsp;*</span
									><span
										v-else-if="
											!isForm &&
											questions[qi].optional &&
											!saysOptional(questions[qi].q)
										"
										class="jv-ask-optional"
									>
										(optional)</span
									>
								</div>
								<span v-if="questions[qi].type === 'multi'" class="jv-ask-hint"
									>Pick any</span
								>
							</div>
							<!-- field: waiting on the field's meta -->
							<div v-if="questions[qi].type === 'loading'" class="jv-ask-loading">
								<LoadingIndicator class="size-4" />
							</div>
							<!-- yes/no, with optional custom labels (e.g. Approve / Reject) -->
							<div v-else-if="questions[qi].type === 'yesno'" class="jv-ask-opts">
								<button
									v-for="(lbl, li) in yesnoLabels(questions[qi])"
									:key="li"
									type="button"
									class="jv-ask-opt jv-ask-chip"
									:class="{ on: isPicked(qi, lbl) }"
									@click="toggleSingle(qi, lbl)"
								>
									<span
										v-if="isPicked(qi, lbl)"
										class="jv-ask-tick"
										v-html="ICON.check"
									/>{{ lbl }}
								</button>
							</div>
							<!-- single / multi choice -->
							<div
								v-else-if="
									questions[qi].type === 'single' ||
									questions[qi].type === 'multi'
								"
								class="jv-ask-opts"
							>
								<button
									v-for="(opt, oi) in questions[qi].options"
									:key="oi"
									type="button"
									class="jv-ask-opt jv-ask-chip"
									:class="{ on: isPicked(qi, opt) }"
									@click="
										questions[qi].type === 'multi'
											? toggleMulti(qi, opt)
											: toggleSingle(qi, opt)
									"
								>
									<span
										v-if="isPicked(qi, opt)"
										class="jv-ask-tick"
										v-html="ICON.check"
									/>{{ opt }}
								</button>
							</div>
							<!-- date / datetime / free text fields -->
							<DateControl
								v-else-if="
									questions[qi].type === 'date' ||
									questions[qi].type === 'datetime'
								"
								:kind="questions[qi].type"
								:ariaLabel="questions[qi].q"
								look="ask"
								:modelValue="sel[qi] || ''"
								@update:modelValue="(v) => pickSingle(qi, v)"
							/>
							<input
								v-else-if="questions[qi].type === 'text'"
								type="text"
								class="jv-ask-field"
								:value="sel[qi] || ''"
								@input="pickSingle(qi, $event.target.value)"
								:aria-label="questions[qi].q"
								@keydown.enter.prevent
							/>
							<!-- select: a Select field's fixed choices -->
							<Select
								v-else-if="questions[qi].type === 'select'"
								class="jv-ask-sel w-full"
								:options="
									questions[qi].options.map((o) => ({ label: o, value: o }))
								"
								:model-value="sel[qi] || ''"
								placeholder="Select"
								@update:model-value="pickSingle(qi, $event)"
							/>
							<!-- number: a field's Int / Float / Currency / Percent. The card's own
							     field, like its date/text/link siblings: a frappe-ui FormControl is
							     styled by Tailwind utilities, and the chat surface's forms-plugin
							     compensation (index.css, `.jv-root :where(input…)`) reverts those to
							     the browser's bare input (jarvis-admin-v2#806). The unit sits inside
							     the same grey box. -->
							<div v-else-if="questions[qi].type === 'number'" class="jv-ask-fwrap">
								<input
									type="text"
									inputmode="decimal"
									class="jv-ask-field"
									:value="sel[qi] || ''"
									placeholder="0"
									:aria-label="questions[qi].q"
									@input="pickSingle(qi, $event.target.value)"
									@keydown.enter.prevent
								/>
								<span v-if="questions[qi].unit" class="jv-ask-unit">{{
									questions[qi].unit
								}}</span>
							</div>
							<!-- link: search a record of the given DocType -->
							<div
								v-else-if="questions[qi].type === 'link'"
								class="jv-ask-link"
								@keydown.esc="onLinkEscape(qi, $event)"
							>
								<input
									type="text"
									class="jv-ask-field"
									:value="
										link[qi] && link[qi].q != null ? link[qi].q : sel[qi] || ''
									"
									@input="
										onLinkSearch(
											qi,
											questions[qi].doctype,
											$event.target.value
										)
									"
									@focus="onLinkFocus(qi, questions[qi].doctype, $event)"
									:aria-label="questions[qi].q"
									:placeholder="
										'Search ' + (questions[qi].doctype || 'records') + '…'
									"
									@blur="onLinkLeave(qi, $event)"
									@keydown.enter.prevent
								/>
								<div
									v-if="
										link[qi] && link[qi].open && (link[qi].items || []).length
									"
									class="jv-ask-linkmenu"
									v-scroll-fade
									@focusout="onLinkLeave(qi, $event)"
								>
									<button
										v-for="(it, ii) in link[qi].items"
										:key="ii"
										type="button"
										@mousedown.prevent="pickLink(qi, it, $event)"
										@click="pickLink(qi, it, $event)"
									>
										<b>{{ it.value }}</b
										><span v-if="it.label" class="jv-ask-linkdesc">{{
											it.label
										}}</span>
									</button>
								</div>
							</div>
							<p v-if="questions[qi].filterError" class="jv-ask-hint">
								{{ questions[qi].filterError }}
							</p>
						</div>
					</div>
				</div>
			</div>
			<div class="jv-ask-foot">
				<input
					v-if="oneTap"
					v-model="other[0]"
					class="jv-ask-field jv-ask-ownin"
					placeholder="Or type your own answer"
					aria-label="Your own answer"
					@input="onOther(0, questions[0].type)"
					@keydown.enter.prevent="submit"
				/>
				<button v-else type="button" class="jv-ask-typei" @click="emit('typeInstead')">
					<span v-html="ICON.pen" />Type instead
				</button>
				<span class="jv-ask-gap" />
				<button type="button" class="jv-ask-skip" :disabled="busy" @click="skip">
					Skip
				</button>
				<button class="jv-ask-submit" :disabled="!ready || busy" @click="submit">
					Send
				</button>
			</div>
		</div>
	</div>
</template>

<script setup>
// AskCard - the ONE renderer for the agent's ```jarvis-ask blocks, as one card: a grey
// header holding the question, then option rows (one question: a tap answers it),
// chips (several questions) or a two-column mini-form (every question a field type),
// and a footer with "Type instead", Skip and Send. Send / a tap / Skip emit the answer
// text as the next user message; the card then folds to one "Answered" line.
//
// Extracted from ChatView so the Dashboards builder pane renders identical
// cards instead of stripping the block into an empty bubble. The parsing /
// readiness / answer-formatting rules live in @/lib/chatAsk, shared with any
// caller; this component owns only the draft state and the interaction.
//
// Styling is the jv-* design tokens (var(--surface-2), var(--cta), …). Those
// are NOT global: the host must sit inside a subtree that binds
// useJarvisTheme().paletteVars (ChatView's root does; the dashboards pane binds
// them on its wrapper, the SkillDetail precedent).
//
// HOSTS MUST KEY THIS BY MESSAGE (`:key="m.name"`). The draft lives in this
// component, and `spec` is typically a computed that re-parses (new object
// identity) on every stream tick — resetting on a `spec` watcher would wipe
// half-made picks. Remounting on a new message is what clears the draft.
import { ref, computed, watch } from "vue";
import { LoadingIndicator, Select } from "frappe-ui";
import { getDoctypeFields, searchLink } from "@/api";
import { controlFor } from "@/lib/docFields";
import DateControl from "@/components/forms/DateControl.vue";
import { DraftLinkFilterError, resolveLinkFilters } from "@/lib/draftLinkFilters";
import { vScrollFade } from "@/composables/useScrollFade";
import {
	ASK_FIELD_TYPES,
	ASK_SKIP_TEXT,
	isAskReady,
	askAnswerText,
	humanizeFieldname,
} from "@/lib/chatAsk";

const props = defineProps({
	// Parsed questions may carry fieldname and child-field parent/parentfield (see parseAsk).
	spec: { type: Object, required: true },
	// True while the host would SILENTLY refuse a submit right now (a send
	// already in flight, a turn's tail still running for this conversation).
	// Gates ONLY the Submit button — the user can keep filling in answers while
	// this is true, they just cannot dispatch until the host would accept it.
	busy: { type: Boolean, default: false },
});
// "submit": the formatted answer text (or the skip line); the host sends it as an ordinary
// user message. "typeInstead": the host moves the cursor to its composer.
const emit = defineEmits(["submit", "typeInstead"]);

// Icons are inline SVG strings (a frappe-ui icon would be one more import every host's
// test mock must carry); stroke follows the text colour.
const svg = (d, n) =>
	`<svg width="${n}" height="${n}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${d}</svg>`;
const ICON = {
	check: svg('<path d="m5 12 5 5 9-10"/>', 14),
	check16: svg('<path d="m5 12 5 5 9-10"/>', 16),
	chev: svg('<path d="m9 6 6 6-6 6"/>', 14),
	help: svg(
		'<circle cx="12" cy="12" r="9"/><path d="M9.6 9.4a2.5 2.5 0 1 1 3.5 2.3c-.7.3-1.1.9-1.1 1.7"/><path d="M12 17h.01"/>',
		16
	),
	form: svg(
		'<rect x="4" y="4" width="16" height="16" rx="3"/><path d="M8 9h8M8 13h8M8 17h4"/>',
		16
	),
	pen: svg('<path d="M4 20h4L19 9l-4-4L4 16z"/>', 14),
};

const sel = ref({}); // qIdx -> string (single/yesno/date/datetime/text/select/link) | string[] (multi)
const other = ref({}); // qIdx -> free-text (option types only)
const link = ref({}); // qIdx -> { q, items, open } for link-type record search
// Locks the card once an answer has actually been DISPATCHED (not just typed).
// Persists across re-renders of the same message (the component is not
// remounted while it keeps the same v-if/:key) so a stale transcript refetch
// can never resurrect a re-clickable card for an ask already answered.
const answered = ref(false);
const skipped = ref(false); // the card was answered with Skip, not with answers
const open = ref(false); // the folded "Answered" line is opened to the read-only list

// An ask whose questions are ALL field-type reads as a compact two-column mini-form.
const isForm = computed(
	() =>
		props.spec.questions.length > 0 &&
		props.spec.questions.every((q) => ASK_FIELD_TYPES.includes(q.type))
);
// ONE single-choice / yes-no question: the options are rows and a tap on one sends it.
const oneTap = computed(
	() =>
		props.spec.questions.length === 1 &&
		["single", "yesno"].includes(props.spec.questions[0].type)
);
// A card with a field in it takes the full 840 column; a pure choice card is 840 / 1.618 = 519.
const wide = computed(() => props.spec.questions.some((q) => ASK_FIELD_TYPES.includes(q.type)));

// A `field` question names a DocType field; the card draws that field's real
// control from its meta (get_doctype_fields, which checks read permission). One
// request per DocType/parent/table context per card; a failure (error, bad response or a hung
// request) is dropped from the cache so it can retry, and the question falls
// back to a text box.
const FIELDS_TIMEOUT_MS = 8000;
const fieldsCache = new Map();
function fetchFields(q) {
	return new Promise((resolve, reject) => {
		const timer = setTimeout(() => reject(new Error("timeout")), FIELDS_TIMEOUT_MS);
		Promise.resolve(getDoctypeFields(q.doctype, q.parent, q.parentfield)).then(
			(r) => {
				clearTimeout(timer);
				if (!r || r.ok === false || !Array.isArray(r.fields)) {
					reject(new Error("bad response"));
				} else resolve(r.fields);
			},
			(e) => {
				clearTimeout(timer);
				reject(e);
			}
		);
	});
}
function loadFields(q) {
	const key = JSON.stringify([q.doctype, q.parent || "", q.parentfield || ""]);
	if (!fieldsCache.has(key)) {
		const p = fetchFields(q);
		p.catch(() => fieldsCache.delete(key));
		fieldsCache.set(key, p);
	}
	return fieldsCache.get(key);
}
const fieldKey = (q) =>
	JSON.stringify([q.doctype, q.fieldname, q.parent || "", q.parentfield || ""]);
const fieldMeta = ref({}); // field/context tuple -> "loading" | "failed" | meta field
watch(
	() => props.spec,
	(spec) => {
		for (const q of spec.questions) {
			const key = fieldKey(q);
			if (q.type !== "field" || fieldMeta.value[key]) continue;
			fieldMeta.value = { ...fieldMeta.value, [key]: "loading" };
			loadFields(q)
				.then((fields) => fields.find((f) => f.fieldname === q.fieldname) || "failed")
				.catch(() => "failed")
				.then((m) => (fieldMeta.value = { ...fieldMeta.value, [key]: m }));
		}
	},
	{ immediate: true }
);
// The question as drawn: a field question becomes the control its meta calls for.
function drawn(q, i) {
	if (q.type !== "field") return q;
	const m = fieldMeta.value[fieldKey(q)];
	const base = {
		...q,
		fromField: true,
		q: q.q || (m && m.label) || humanizeFieldname(q.fieldname),
	};
	if (m === "loading" || !m) return { ...base, type: "loading" };
	if (m === "failed") return { ...base, type: "text" };
	if (link.value[i]?.filterError)
		return { ...base, type: "text", filterError: link.value[i].filterError };
	const [control, opts] = controlFor(m.fieldtype, m.options);
	if (control === "select") {
		const options = opts.filter(Boolean);
		return options.length ? { ...base, type: "select", options } : { ...base, type: "text" };
	}
	if (control === "link") {
		try {
			resolveLinkFilters(m, {}, null);
		} catch (e) {
			if (e instanceof DraftLinkFilterError)
				return { ...base, type: "text", filterError: e.message };
			throw e;
		}
		return opts
			? {
					...base,
					type: "link",
					doctype: opts,
					linkField: m,
					referenceDoctype: q.parent || q.doctype,
			  }
			: { ...base, type: "text" };
	}
	if (control === "check") return { ...base, type: "yesno", options: [] };
	if (control === "date" || control === "datetime") return { ...base, type: control };
	if (control === "number") return { ...base, type: "number" };
	return { ...base, type: "text" };
}
const questions = computed(() => props.spec.questions.map(drawn));
const ready = computed(() => isAskReady({ questions: questions.value }, sel.value, other.value));
// An optional question (parseAsk: `optional: true`, `required: false`, or a label
// ending in "(optional)") never holds Send back while blank. A form marks the REQUIRED
// ones with a red *; a choice card writes "(optional)" after a flag-marked one.
const hasRequired = computed(() => questions.value.some((q) => !q.optional));
const yesnoLabels = (q) => (q.options.length === 2 ? q.options : ["Yes", "No"]);
const choiceOptions = (q) => (q.type === "yesno" ? yesnoLabels(q) : q.options);
const headerTitle = computed(() => {
	if (oneTap.value) return questions.value[0].q;
	if (props.spec.title) return props.spec.title;
	if (questions.value.length === 1) return "A quick question";
	return isForm.value ? "A few details" : "A few questions";
});
// Form cells, in order: the wide column then the side column (488 : 304). Two numbers in
// a row share the wide column (236 + 16 + 236).
const cells = computed(() => {
	const out = [];
	const qs = questions.value;
	if (!isForm.value) return qs.map((_, i) => ({ items: [i] }));
	let col = 0;
	for (let i = 0; i < qs.length; i++) {
		if (col === 0 && qs[i].type === "number" && qs[i + 1]?.type === "number") {
			out.push({ items: [i, i + 1] });
			i++;
		} else out.push({ items: [i] });
		col = 1 - col;
	}
	return out;
});
function hasAnswer(i) {
	const v = sel.value[i];
	return (
		(Array.isArray(v) ? v.length > 0 : v != null && String(v).trim() !== "") ||
		!!(other.value[i] || "").trim()
	);
}
const answeredCount = computed(() => questions.value.filter((_, i) => hasAnswer(i)).length);
// What went to the agent, for the folded line and the opened list: each answer with a
// number's unit ("40 Nos"); display only, the sent text carries the bare number.
function answerOf(q, i) {
	const v = sel.value[i];
	const free = (other.value[i] || "").trim();
	const parts = Array.isArray(v) ? v.slice() : v != null && v !== "" && !free ? [v] : [];
	if (free) parts.push(free);
	const text = parts.join(", ");
	return text && q.unit ? `${text} ${q.unit}` : text;
}
const summaryRows = computed(() => questions.value.map((q, i) => ({ q: q.q, a: answerOf(q, i) })));
const foldText = computed(() =>
	skipped.value
		? ""
		: summaryRows.value
				.map((r) => r.a)
				.filter(Boolean)
				.join(" · ")
);
const saysOptional = (text) => /\(\s*optional\s*\)\s*$/i.test(text || "");
const linkSeq = {};
watch(
	() => props.spec.questions.map((q) => JSON.stringify([q.type, fieldKey(q)])),
	(keys, previous) => {
		keys.forEach((key, i) => {
			if (key === previous[i]) return;
			linkSeq[i] = (linkSeq[i] || 0) + 1;
			sel.value = { ...sel.value, [i]: "" };
			link.value = { ...link.value, [i]: {} };
		});
	}
);

async function onLinkSearch(i, doctype, val) {
	if (answered.value) return;
	const seq = (linkSeq[i] = (linkSeq[i] || 0) + 1);
	const q = questions.value[i];
	if (val !== sel.value[i]) sel.value = { ...sel.value, [i]: "" };
	link.value = { ...link.value, [i]: { q: val, items: [], open: true, pending: !!doctype } };
	if (!doctype) return;
	try {
		const filters = q.linkField ? resolveLinkFilters(q.linkField, {}, null) : [];
		// Preserve the existing lookup for a parentless field with no constraints.
		const r =
			q.linkField && (q.parent || filters.length)
				? await searchLink(doctype, val, 8, q.referenceDoctype, q.fieldname, filters)
				: await searchLink(doctype, val);
		if (seq !== linkSeq[i]) return;
		const items = (r || [])
			.map((x) => ({ value: x.value, label: x.description || "" }))
			.slice(0, 8);
		link.value = { ...link.value, [i]: { q: val, items, open: true } };
	} catch (e) {
		if (seq !== linkSeq[i]) return;
		link.value = {
			...link.value,
			[i]: {
				q: val,
				items: [],
				open: true,
				...(e instanceof DraftLinkFilterError ? { filterError: e.message } : {}),
			},
		};
	}
}
// Focus moves between the input and the suggestions of ONE question stay inside
// the widget; only a move out of it (or to nothing) closes the menu.
const linkWrap = (e) => e.currentTarget.closest(".jv-ask-link");
const insideLink = (e) => !!e.relatedTarget && !!linkWrap(e)?.contains(e.relatedTarget);
// Our own focus restore must not look like the user focusing the field (that
// would start a lookup).
let restoringFocus = false;
function restoreInputFocus(e) {
	const input = linkWrap(e)?.querySelector("input");
	if (!input) return;
	restoringFocus = true;
	try {
		input.focus();
	} finally {
		restoringFocus = false;
	}
}
function onLinkFocus(i, doctype, e) {
	if (restoringFocus || insideLink(e)) return;
	onLinkSearch(i, doctype, (link.value[i] && link.value[i].q) || "");
}
function onLinkLeave(i, e) {
	if (insideLink(e)) return;
	closeLink(i);
}
// Escape closes an open (or still loading) dropdown and nothing else, so the
// host's own Escape handling still runs when there is nothing to close.
function onLinkEscape(i, e) {
	const cur = link.value[i];
	if (answered.value || !cur || !cur.open || !(cur.pending || (cur.items || []).length)) return;
	e.preventDefault();
	e.stopPropagation();
	restoreInputFocus(e);
	closeLink(i);
}
// A pointer pick fires mousedown then click; the second finds the menu already
// closed and does nothing. Keyboard Enter/Space only produces the click.
function pickLink(i, item, e) {
	const cur = link.value[i];
	if (!cur || !cur.open || !(cur.items || []).includes(item)) return;
	// Move focus back to the input BEFORE the focused suggestion is removed.
	restoreInputFocus(e);
	linkSeq[i] = (linkSeq[i] || 0) + 1;
	sel.value = { ...sel.value, [i]: item.value };
	link.value = { ...link.value, [i]: { q: item.value, items: [], open: false } };
}
// Hide the record dropdown when focus leaves the field and its suggestions
// (clicking elsewhere on the screen / tabbing away). @mousedown.prevent on the
// result buttons lets a pointer pick land before the blur fires.
function closeLink(i) {
	linkSeq[i] = (linkSeq[i] || 0) + 1;
	const cur = link.value[i];
	if (cur && cur.open) link.value = { ...link.value, [i]: { ...cur, open: false } };
}
function pickSingle(i, opt) {
	sel.value = { ...sel.value, [i]: opt };
}
// Option BUTTONS (single/yesno) toggle: clicking the picked option again
// unselects it, and picking one clears the "Other…" text (they're exclusive —
// both being sent as the answer was a reported bug).
function toggleSingle(i, opt) {
	const cur = sel.value[i];
	sel.value = { ...sel.value, [i]: cur === opt ? "" : opt };
	if (cur !== opt && (other.value[i] || "").trim()) {
		other.value = { ...other.value, [i]: "" };
	}
}
// Typing in "Other…" clears a picked option for single/yesno (mirror of the above).
function onOther(i, qtype) {
	if (qtype !== "multi" && (other.value[i] || "").trim() && sel.value[i]) {
		sel.value = { ...sel.value, [i]: "" };
	}
}
function toggleMulti(i, opt) {
	const cur = Array.isArray(sel.value[i]) ? sel.value[i].slice() : [];
	const ix = cur.indexOf(opt);
	if (ix >= 0) cur.splice(ix, 1);
	else cur.push(opt);
	sel.value = { ...sel.value, [i]: cur };
}
function isPicked(i, opt) {
	const v = sel.value[i];
	return Array.isArray(v) ? v.includes(opt) : v === opt;
}
function submit() {
	if (!ready.value || answered.value || props.busy) return;
	// Lock BEFORE emitting (optimistic): a second click — or a re-render from
	// the next transcript refetch — must not dispatch a second answer for this
	// ask. Gated on props.busy too: if the host would refuse right now, locking
	// first would silently swallow the answers with no way to retry (the same
	// failure mode the REFUSE comment below already guards against for the
	// picks themselves).
	answered.value = true;
	// Emit and keep the picks (the folded summary reads them). The card is keyed by
	// message, so it unmounts the moment the next assistant message arrives — there is
	// nothing to reset. And a host is allowed to REFUSE the text (a send already in
	// flight, a dictation still transcribing): clearing first would silently swallow the
	// answers and leave the user staring at an empty, disabled card.
	emit("submit", askAnswerText({ questions: questions.value }, sel.value, other.value));
}
// One tap on the single question's row answers it. A busy host would refuse the text, so
// the pick is kept and Send stays live instead of locking the card.
function pickOne(i, opt) {
	sel.value = { ...sel.value, [i]: opt };
	other.value = { ...other.value, [i]: "" };
	if (!props.busy) submit();
}
// Keys 1-9 pick the row of the same number while focus is inside the card (not in a field).
function onKey(e) {
	if (!oneTap.value || e.metaKey || e.ctrlKey || e.altKey) return;
	if (["INPUT", "TEXTAREA", "SELECT"].includes(e.target?.tagName)) return;
	if (!/^[1-9]$/.test(e.key)) return;
	const opt = choiceOptions(questions.value[0])[Number(e.key) - 1];
	if (opt) pickOne(0, opt);
}
// Skip answers with one short line the agent reads as "carry on without these answers"
// (the chat-blocks skill teaches it).
function skip() {
	if (answered.value || props.busy) return;
	answered.value = true;
	skipped.value = true;
	emit("submit", ASK_SKIP_TEXT);
}
</script>

<style scoped>
/* Ask card. Sizes: 8 px grid, 840 / 1.618 = 519 (choice card), form inner 808 = 488 + 16 + 304
   (488 : 304 = 1.6 : 1; two numbers share the wide column, 236 + 16 + 236); header 48, field /
   chip / button 32, option row 40, padding 16. Under 560 px of column (a phone, or a narrow
   pane) every control is 48 and Send : Skip = 1.618 : 1. */
.jv-askwrap {
	container-type: inline-size;
	width: 100%;
	max-width: 840px;
	margin-top: 12px;
}
.jv-ask {
	position: relative;
	box-sizing: border-box;
	width: 100%;
	border: 1px solid var(--border-2);
	background: var(--surface);
	border-radius: 12px;
	font-size: 13.5px;
	color: var(--text);
}
.jv-ask--narrow {
	max-width: 519px;
}
.jv-ask:focus {
	outline: none;
}
.jv-ask-head {
	display: flex;
	align-items: center;
	gap: 8px;
	min-height: 48px;
	box-sizing: border-box;
	padding: 8px 16px;
	background: var(--surface-1);
	border-bottom: 1px solid var(--border);
	border-radius: 11px 11px 0 0;
}
.jv-ask-hicon {
	display: flex;
	flex: none;
	color: var(--text-3);
}
.jv-ask-hicon--ok {
	color: var(--green, #16a34a);
}
.jv-ask-title {
	flex: 1;
	min-width: 0;
	font-size: 14px;
	font-weight: 600;
	line-height: 20px;
	color: var(--text);
}
.jv-ask-meta {
	font-size: 12.5px;
	color: var(--text-3);
	white-space: nowrap;
}
.jv-ask-star {
	color: var(--red, #dc2626);
}
.jv-ask-body {
	padding: 16px;
}
.jv-ask--rows .jv-ask-body {
	padding: 8px;
}
.jv-ask-stack {
	display: flex;
	flex-direction: column;
	gap: 24px;
}
.jv-ask-grid {
	display: grid;
	grid-template-columns: minmax(0, 488fr) minmax(0, 304fr);
	gap: 16px;
}
.jv-ask-cell.pair {
	display: grid;
	grid-template-columns: minmax(0, 1fr) minmax(0, 1fr);
	gap: 16px;
}
.jv-ask-q {
	min-width: 0;
}
.jv-ask-qrow {
	display: flex;
	justify-content: space-between;
	align-items: baseline;
	gap: 8px;
	margin-bottom: 8px;
}
.jv-ask-qt {
	font-size: 13.5px;
	font-weight: 500;
	line-height: 20px;
	color: var(--text);
}
.jv-ask--form .jv-ask-qrow {
	margin-bottom: 4px;
}
.jv-ask--form .jv-ask-qt {
	font-size: 12.5px;
	font-weight: 400;
	line-height: 16px;
	color: var(--text-2);
}
.jv-ask-optional {
	font-weight: 400;
	color: var(--text-3);
}
.jv-ask-loading {
	display: flex;
	padding: 8px 0;
	color: var(--text-3);
}
.jv-ask-rows {
	display: flex;
	flex-direction: column;
	gap: 4px;
}
.jv-ask-opts {
	display: flex;
	flex-wrap: wrap;
	gap: 8px;
}
.jv-ask-opt {
	display: inline-flex;
	align-items: center;
	box-sizing: border-box;
	font-family: inherit;
	font-size: 13.5px;
	cursor: pointer;
	transition: border-color 0.12s, background 0.12s, color 0.12s;
}
.jv-ask-chip {
	gap: 6px;
	height: 32px;
	padding: 0 12px;
	border: 1px solid transparent;
	border-radius: 8px;
	background: var(--surface-2);
	color: var(--text-2);
}
.jv-ask-chip:hover {
	color: var(--text);
}
.jv-ask-chip.on {
	border-color: var(--text);
	background: var(--surface);
	color: var(--text);
	font-weight: 500;
}
.jv-ask-tick {
	display: flex;
}
.jv-ask-row {
	gap: 12px;
	width: 100%;
	height: 40px;
	padding: 0 12px;
	border: 0;
	border-radius: 8px;
	background: transparent;
	color: var(--text);
	text-align: left;
}
.jv-ask-row:hover {
	background: var(--surface-2);
}
.jv-ask-row.on {
	background: var(--surface-2);
	font-weight: 500;
}
.jv-ask-key {
	display: flex;
	flex: none;
	align-items: center;
	justify-content: center;
	box-sizing: border-box;
	width: 20px;
	height: 20px;
	border: 1px solid var(--border-2);
	border-radius: 6px;
	background: var(--surface);
	font-size: 12px;
	color: var(--text-3);
}
.jv-ask-hint {
	font-size: 12.5px;
	color: var(--text-3);
	white-space: nowrap;
}
p.jv-ask-hint {
	margin: 4px 0 0;
	white-space: normal;
}
/* Fields: the filled grey input, 32 px. */
.jv-ask-field,
.jv-ask-fwrap,
.jv-ask :deep(.jv-ask-sel.jv-ask-sel),
.jv-ask :deep(.jv-datectl--ask input) {
	box-sizing: border-box;
	width: 100%;
	height: 32px;
	padding: 0 12px;
	background: var(--surface-2);
	border: 1px solid transparent;
	border-radius: 8px;
	font-family: inherit;
	font-size: 13.5px;
	color: var(--text);
	outline: none;
	box-shadow: none;
}
.jv-ask-field::placeholder {
	color: var(--text-3);
	opacity: 1;
}
.jv-ask :deep(.jv-ask-sel.jv-ask-sel) {
	min-height: 32px;
	color: var(--text);
	justify-content: space-between;
	text-align: left;
}
.jv-ask :deep(.jv-ask-sel.jv-ask-sel)[data-placeholder] {
	color: var(--text-3);
}
.jv-ask-field:focus,
.jv-ask-fwrap:focus-within,
.jv-ask :deep(.jv-ask-sel.jv-ask-sel):focus-visible,
.jv-ask :deep(.jv-ask-sel.jv-ask-sel)[data-state="open"],
.jv-ask :deep(.jv-datectl--ask input:focus) {
	background: var(--surface);
	border-color: var(--text-3);
	box-shadow: 0 0 0 3px var(--surface-3);
}
.jv-ask-fwrap {
	display: flex;
	align-items: center;
	gap: 8px;
}
.jv-ask-fwrap .jv-ask-field {
	flex: 1;
	min-width: 0;
	height: 100%;
	padding: 0;
	background: transparent;
	border: 0;
	box-shadow: none;
}
.jv-ask-unit {
	font-size: 12.5px;
	color: var(--text-3);
}
.jv-ask-link {
	position: relative;
}
.jv-ask-linkmenu {
	position: absolute;
	left: 0;
	right: 0;
	top: calc(100% + 4px);
	z-index: 20;
	background: var(--surface);
	border: 1px solid var(--border-2);
	border-radius: 8px;
	box-shadow: 0 8px 24px rgba(20, 20, 30, 0.14);
	padding: 4px;
	max-height: 220px;
	overflow-y: auto;
}
.jv-ask-linkmenu button {
	display: flex;
	align-items: center;
	justify-content: space-between;
	gap: 8px;
	width: 100%;
	min-height: 32px;
	text-align: left;
	padding: 0 8px;
	background: transparent;
	border: none;
	border-radius: 6px;
	font-family: inherit;
	font-size: 13.5px;
	color: var(--text);
	cursor: pointer;
	overflow-wrap: anywhere;
}
.jv-ask-linkmenu button b {
	font-weight: 400;
}
.jv-ask-linkdesc {
	font-size: 12.5px;
	color: var(--text-3);
	text-align: right;
}
.jv-ask-linkmenu button:hover {
	background: var(--surface-2);
}
/* Footer: Type instead (left), Skip + Send (right). One tap card: own-answer field instead. */
.jv-ask-foot {
	display: flex;
	align-items: center;
	gap: 8px;
	padding: 12px 16px;
	border-top: 1px solid var(--border);
}
.jv-ask-gap {
	flex: 1;
}
.jv-ask-ownin {
	flex: 1;
	width: auto;
}
.jv-ask-ownin + .jv-ask-gap {
	display: none;
}
.jv-ask-typei,
.jv-ask-skip,
.jv-ask-submit {
	display: inline-flex;
	align-items: center;
	justify-content: center;
	gap: 6px;
	box-sizing: border-box;
	height: 32px;
	padding: 0 14px;
	border: 0;
	border-radius: 8px;
	font-family: inherit;
	font-size: 13.5px;
	font-weight: 500;
	white-space: nowrap;
	cursor: pointer;
}
.jv-ask-typei,
.jv-ask-skip {
	background: transparent;
	color: var(--text-2);
}
.jv-ask-typei {
	margin-left: -8px;
	padding: 0 8px;
}
.jv-ask-typei > span {
	display: flex;
}
.jv-ask-typei:hover,
.jv-ask-skip:hover {
	color: var(--text);
}
.jv-ask-submit {
	background: var(--cta);
	color: var(--cta-fg);
}
.jv-ask-submit:hover {
	opacity: 0.9;
}
.jv-ask-submit:disabled {
	background: var(--surface-3);
	color: var(--text-3);
	opacity: 1;
	cursor: default;
}
.jv-ask-skip:disabled {
	opacity: 0.55;
	cursor: default;
}
button:focus-visible,
.jv-ask-field:focus-visible {
	outline: 2px solid var(--text);
	outline-offset: 2px;
}
.jv-ask-field:focus-visible,
.jv-ask-fwrap .jv-ask-field:focus-visible {
	outline: none;
}
/* Answered: one 40 px line, opening to the read-only list. */
.jv-ask-fold {
	display: flex;
	align-items: center;
	gap: 8px;
	box-sizing: border-box;
	width: 100%;
	height: 40px;
	padding: 0 12px;
	border: 1px solid var(--border-2);
	border-radius: 10px;
	background: var(--surface-1);
	font-family: inherit;
	font-size: 13px;
	color: var(--text-2);
	text-align: left;
	cursor: pointer;
}
.jv-ask-fold:disabled {
	cursor: default;
}
.jv-ask-foldtick {
	display: flex;
	color: var(--green, #16a34a);
}
.jv-ask-foldtxt {
	flex: 1;
	min-width: 0;
	white-space: nowrap;
	overflow: hidden;
	text-overflow: ellipsis;
}
.jv-ask-foldtxt b {
	font-weight: 500;
	color: var(--text);
}
.jv-ask-foldchev {
	display: flex;
	color: var(--text-3);
	transition: transform 0.12s;
}
.jv-ask-foldchev.open {
	transform: rotate(90deg);
}
.jv-ask--summary {
	margin-top: 8px;
}
.jv-ask-sumlist {
	display: flex;
	flex-direction: column;
	gap: 16px;
}
.jv-ask-sumq {
	margin-bottom: 4px;
	font-size: 12.5px;
	line-height: 16px;
	color: var(--text-2);
}
.jv-ask-suma {
	font-size: 14px;
	line-height: 1.6;
	color: var(--text);
}
.jv-ask-suma.none {
	color: var(--text-3);
}
/* A phone, or a narrow pane: one column, 48 px controls, Skip : Send = 1 : 1.618. */
@container (max-width: 560px) {
	.jv-ask-grid {
		grid-template-columns: minmax(0, 1fr);
	}
	.jv-ask-cell.pair {
		gap: 8px;
	}
	.jv-ask-chip,
	.jv-ask-field,
	.jv-ask-fwrap,
	.jv-ask :deep(.jv-ask-sel.jv-ask-sel),
	.jv-ask :deep(.jv-datectl--ask input),
	.jv-ask-typei,
	.jv-ask-skip,
	.jv-ask-submit {
		height: 48px;
	}
	.jv-ask-row {
		height: 48px;
	}
	.jv-ask-foot {
		display: grid;
		grid-template-columns: minmax(0, 1fr) minmax(0, 1.618fr);
		gap: 8px;
	}
	.jv-ask-gap {
		display: none;
	}
	.jv-ask-ownin {
		grid-column: 1 / -1;
	}
	.jv-ask-typei {
		grid-column: 1 / -1;
		order: 3;
		margin-left: 0;
	}
	.jv-ask-skip {
		background: var(--surface-3);
		color: var(--text);
	}
}
</style>
