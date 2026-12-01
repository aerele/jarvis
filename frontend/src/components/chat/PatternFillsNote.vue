<script setup>
// PatternFillsNote - the "From pattern" block on a create card (classic confirm card
// and draft card). Lists the values Behavioural Learning filled into this document
// (card.pattern_fills, sealed with the card) and the ones it only suggests
// (card.pattern_suggestions: price list and other values that change the amount).
//
//   filled:    "⚡ Payment Terms: LRN Net 45 · from pattern (30 of 30 invoices)"
//              [Save as default] -> inline confirm -> save_pattern_default
//   suggested: "💡 Usually Price List: Wholesale (30 of 30 invoices)  [Use it]"
//              -> sends Jarvis a request through the host's provided
//              `jvSendToJarvis` (the card is sealed, so Jarvis re-proposes it with the
//              new value); emits `say` when no host provides one.
//   skipped:   the in-chat draft passes the fields the person turned off. Each
//              filled row then gets [Don't fill] / [Fill it] (emits `skip`
//              (field, on)), and a skipped row is struck through: Create leaves
//              it blank. The sealed confirm card passes nothing (no toggle).
//
// Plain elements and its own styles (like DraftCard) so it renders the same in the
// desktop and phone apps.
import { computed, inject, reactive } from "vue";
import { errMessage } from "@/lib/errors";
import { __ } from "@/lib/i18n";

const props = defineProps({
	card: { type: Object, required: true },
	// Fields turned off on the in-chat draft; null hides the toggle.
	skipped: { type: Array, default: null },
});
const emit = defineEmits(["say", "skip"]);
// Provided by ChatView: sends a chat message as the user.
const sendToJarvis = inject("jvSendToJarvis", null);

const filled = computed(() =>
	Array.isArray(props.card.pattern_fills) ? props.card.pattern_fills : []
);
const suggested = computed(() =>
	Array.isArray(props.card.pattern_suggestions) ? props.card.pattern_suggestions : []
);
// Per-pattern UI state: "confirm" (asking), "saving", "saved", or an error message.
const state = reactive({});

function isSkipped(f) {
	return Array.isArray(props.skipped) && props.skipped.includes(f.field);
}

function masterLabel(f) {
	const m = f.master || {};
	return m.doctype && m.name ? `${m.doctype} ${m.name}` : __("the record");
}

async function save(f) {
	state[f.pattern] = "saving";
	try {
		// Loaded on click: the cards that mount this block are rendered in tests and
		// hosts that never load frappe-ui.
		const { savePatternDefault } = await import("@/api/draftFills");
		await savePatternDefault(f.pattern);
		state[f.pattern] = "saved";
	} catch (e) {
		state[f.pattern] = "error:" + errMessage(e, __("Could not save the default."));
	}
}

function useSuggestion(s) {
	const text = `Use ${s.label} "${s.value}" for this ${props.card.doctype || "document"}.`;
	if (sendToJarvis) sendToJarvis(text);
	else emit("say", text);
}
</script>

<template>
	<div
		v-if="filled.length || suggested.length"
		class="pfn"
		:aria-label="__('Values from past documents')"
	>
		<p v-if="filled.length" class="pfn-summary" role="note">
			{{
				filled.length === 1
					? __("1 value was auto-filled from past documents. Check before confirming.")
					: __(
							"{0} values were auto-filled from past documents. Check before confirming.",
							[filled.length]
					  )
			}}
		</p>
		<div v-for="f in filled" :key="'f' + f.pattern" class="pfn-row">
			<span class="pfn-text" :class="{ 'pfn-skipped': isSkipped(f) }">
				<span aria-hidden="true">⚡</span>
				<b>{{ f.label }}: {{ f.value }}</b>
				<span class="pfn-muted"> · {{ __("from pattern ({0})", [f.evidence]) }}</span>
			</span>
			<template v-if="skipped">
				<template v-if="isSkipped(f)">
					<span class="pfn-muted">{{ __("Will stay blank") }}</span>
					<button type="button" class="pfn-btn" @click="emit('skip', f.field, false)">
						{{ __("Fill it") }}
					</button>
				</template>
				<button v-else type="button" class="pfn-btn" @click="emit('skip', f.field, true)">
					{{ __("Don't fill") }}
				</button>
			</template>
			<template v-if="f.can_save_default && f.master && !isSkipped(f)">
				<span v-if="state[f.pattern] === 'saved'" class="pfn-ok"
					>✓ {{ __("Saved as default") }}</span
				>
				<span v-else-if="state[f.pattern] === 'confirm'" class="pfn-confirm">
					{{ __("Set as default on {0}?", [masterLabel(f)]) }}
					<button type="button" class="pfn-btn pfn-primary" @click="save(f)">
						{{ __("Confirm") }}
					</button>
					<button type="button" class="pfn-btn" @click="state[f.pattern] = null">
						{{ __("Cancel") }}
					</button>
				</span>
				<span v-else-if="state[f.pattern] === 'saving'" class="pfn-muted">{{
					__("Saving…")
				}}</span>
				<button v-else type="button" class="pfn-btn" @click="state[f.pattern] = 'confirm'">
					{{ __("Save as default") }}
				</button>
			</template>
			<span
				v-if="
					typeof state[f.pattern] === 'string' && state[f.pattern].startsWith('error:')
				"
				class="pfn-err"
				role="alert"
				>{{ state[f.pattern].slice(6) }}</span
			>
		</div>
		<div v-for="s in suggested" :key="'s' + s.pattern" class="pfn-row">
			<span class="pfn-text">
				<span aria-hidden="true">💡</span>
				{{ __("Usually") }} <b>{{ s.label }}: {{ s.value }}</b>
				<span class="pfn-muted"> ({{ s.evidence }})</span>
			</span>
			<button type="button" class="pfn-btn" @click="useSuggestion(s)">
				{{ __("Use it") }}
			</button>
		</div>
	</div>
</template>

<style scoped>
.pfn {
	margin-top: 8px;
	padding: 8px 10px;
	border: 1px solid var(--outline-gray-2, #e2e2e2);
	border-radius: 8px;
	background: var(--surface-gray-1, #f8f8f8);
	font-size: 13px;
	display: flex;
	flex-direction: column;
	gap: 6px;
}
.pfn-summary {
	margin: 0;
	color: var(--ink-amber-3, #a15c07);
}
.pfn-row {
	display: flex;
	flex-wrap: wrap;
	align-items: center;
	gap: 6px 10px;
}
.pfn-text {
	flex: 1 1 auto;
	min-width: 0;
}
.pfn-muted {
	color: var(--ink-gray-5, #7c7c7c);
}
.pfn-skipped {
	text-decoration: line-through;
	opacity: 0.6;
}
.pfn-ok {
	color: var(--ink-green-3, #137333);
}
.pfn-err {
	color: var(--ink-red-3, #c0392b);
	flex-basis: 100%;
}
.pfn-confirm {
	display: inline-flex;
	align-items: center;
	gap: 6px;
}
.pfn-btn {
	border: 1px solid var(--outline-gray-3, #cfcfcf);
	background: var(--surface-white, #fff);
	border-radius: 6px;
	padding: 2px 8px;
	font-size: 12px;
	cursor: pointer;
}
.pfn-primary {
	background: var(--surface-gray-7, #171717);
	color: var(--ink-white, #fff);
	border-color: transparent;
}
</style>
