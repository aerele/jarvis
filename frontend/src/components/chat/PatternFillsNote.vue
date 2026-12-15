<script setup>
// PatternFillsNote - the "filled from a pattern" block on a create card (classic confirm card
// and draft card). Lists the values Behavioural Learning filled into this document
// (card.pattern_fills, sealed with the card) and the ones it only suggests
// (card.pattern_suggestions: price list and other values that change the amount, and
// any value that differs from the draft's own and is not known to be copied).
//
//   filled:    [zap] "Payment Terms: LRN Net 45 · Used on 30 of the last 30 invoices for ABC"
//              [Save as default] -> inline confirm -> save_pattern_default
//              Fills an empty field, or replaces a value Jarvis copied from a past record.
//              A fill with `replaces` shows "(replaces Net 30)"; [Don't fill] brings that back.
//   matched:   [check] "Payment Terms: LRN Net 45 · Used on 30 of the last 30 invoices for ABC"
//              (card.pattern_matches: the draft already had the finding's value,
//              often copied by Jarvis from past invoices; nothing was filled, so
//              no toggle) [Save as default]
//   suggested: [info] "Suggested Price List: Wholesale · Used on 30 of the last 30 …" [Use it]
//              "(instead of Standard Selling)" when the draft has another value.
//              On the in-chat draft (`used` passed) it is chosen right here: the row
//              shows "Will be used" + [Undo] (emits `use` (field, on)), and Create
//              fills it. On the sealed confirm card (no `used`) it
//              sends Jarvis a request through the host's provided
//              `jvSendToJarvis` (the card is sealed, so Jarvis re-proposes it with the
//              new value); emits `say` when no host provides one.
//   skipped:   the in-chat draft passes the fields the person turned off. Each
//              filled row then gets [Don't fill] / [Fill it] (emits `skip`
//              (field, on)), and a skipped row is struck through: Create leaves
//              it blank. The sealed confirm card passes nothing (no toggle).
//
// Buttons are frappe-ui Buttons, so they follow the light / dark theme.
import { computed, inject, reactive } from "vue";
import { Button, FeatherIcon } from "frappe-ui";
import { errMessage } from "@/lib/errors";
import { __ } from "@/lib/i18n";

const props = defineProps({
	card: { type: Object, required: true },
	// Fields turned off on the in-chat draft; null hides the toggle.
	skipped: { type: Array, default: null },
	// Suggested fields chosen with "Use it" on the in-chat draft; null = sealed card.
	used: { type: Array, default: null },
	// The parked confirm card this note is on (null for the live in-chat draft,
	// which has none): passed to jvSendToJarvis so "Use it" dismisses only ITS
	// card, not every pending card in the chat.
	token: { type: String, default: null },
});
const emit = defineEmits(["say", "skip", "use"]);
// Provided by ChatView: sends a chat message as the user.
const sendToJarvis = inject("jvSendToJarvis", null);

const filled = computed(() =>
	Array.isArray(props.card.pattern_fills) ? props.card.pattern_fills : []
);
const suggested = computed(() =>
	Array.isArray(props.card.pattern_suggestions) ? props.card.pattern_suggestions : []
);
const matched = computed(() =>
	Array.isArray(props.card.pattern_matches) ? props.card.pattern_matches : []
);
// Values taken from one past record, with no pattern behind them.
const copied = computed(() => props.card.copied_from || null);
// Filled and matched values share one row layout; only filled ones can be skipped.
const rows = computed(() => [
	...filled.value.map((f) => ({ ...f, kind: "filled" })),
	...matched.value.map((f) => ({ ...f, kind: "matched" })),
]);
// Per-pattern UI state: "confirm" (asking), "saving", "saved", or an error message.
const state = reactive({});

function isSkipped(f) {
	return f.kind === "filled" && Array.isArray(props.skipped) && props.skipped.includes(f.field);
}

function masterLabel(f) {
	const m = f.master || {};
	return m.doctype && m.name ? `${m.doctype} ${m.name}` : __("the record");
}

async function save(f) {
	state[f.pattern] = "saving";
	try {
		// Loaded on click: keeps the API module out of the chat's first load.
		const { savePatternDefault } = await import("@/api/draftFills");
		await savePatternDefault(f.pattern);
		state[f.pattern] = "saved";
	} catch (e) {
		state[f.pattern] = "error:" + errMessage(e, __("Could not save the default."));
	}
}

function hasReplaces(f) {
	return f.replaces !== undefined && f.replaces !== null && f.replaces !== "";
}

function isUsed(s) {
	return Array.isArray(props.used) && props.used.includes(s.field);
}

function useSuggestion(s) {
	if (Array.isArray(props.used)) {
		emit("use", s.field, true);
		return;
	}
	const text = __('Use {0} "{1}" for this {2}.', [
		s.label,
		s.value,
		props.card.doctype || __("document"),
	]);
	if (sendToJarvis) sendToJarvis(text, props.token);
	else emit("say", text);
}
</script>

<template>
	<div
		v-if="rows.length || suggested.length || copied"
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
		<div v-for="f in rows" :key="f.kind + f.field" class="pfn-row">
			<span class="pfn-text" :class="{ 'pfn-skipped': isSkipped(f) }">
				<FeatherIcon name="zap" class="pfn-ico" aria-hidden="true" />
				<b>{{ f.label }}: {{ f.value }}</b>
				<span v-if="f.kind === 'filled' && hasReplaces(f)" class="pfn-muted">
					{{
						f.copied_from
							? __("(replaces {0} from {1})", [f.replaces, f.copied_from])
							: __("(replaces {0})", [f.replaces])
					}}</span
				>
				<span class="pfn-muted"> · {{ __("From pattern") }} · {{ f.evidence }}</span>
			</span>
			<template v-if="skipped && f.kind === 'filled'">
				<template v-if="isSkipped(f)">
					<span class="pfn-muted">{{
						hasReplaces(f) ? __("Will keep {0}", [f.replaces]) : __("Will stay blank")
					}}</span>
					<Button
						size="sm"
						variant="subtle"
						:label="__('Fill it')"
						:aria-label="__('Fill it: {0}', [f.label])"
						@click="emit('skip', f.field, false)"
					/>
				</template>
				<Button
					v-else
					size="sm"
					variant="subtle"
					:label="__('Don\'t fill')"
					:aria-label="__('Don\'t fill: {0}', [f.label])"
					@click="emit('skip', f.field, true)"
				/>
			</template>
			<template v-if="f.can_save_default && f.master && !isSkipped(f)">
				<span v-if="state[f.pattern] === 'saved'" class="pfn-ok"
					>✓ {{ __("Saved as default") }}</span
				>
				<span v-else-if="state[f.pattern] === 'confirm'" class="pfn-confirm">
					{{ __("Set as default on {0}?", [masterLabel(f)]) }}
					<Button size="sm" variant="solid" :label="__('Confirm')" @click="save(f)" />
					<Button
						size="sm"
						variant="subtle"
						:label="__('Cancel')"
						@click="state[f.pattern] = null"
					/>
				</span>
				<Button
					v-else-if="state[f.pattern] === 'saving'"
					size="sm"
					variant="solid"
					:label="__('Confirm')"
					:loading="true"
				/>
				<Button
					v-else
					size="sm"
					variant="subtle"
					:label="__('Save as default')"
					:aria-label="__('Save as default: {0}', [f.label])"
					@click="state[f.pattern] = 'confirm'"
				/>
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
		<div v-for="s in suggested" :key="'s' + s.field" class="pfn-row">
			<span class="pfn-text">
				<FeatherIcon name="info" class="pfn-ico" aria-hidden="true" />
				{{ __("Suggested") }} <b>{{ s.label }}: {{ s.value }}</b>
				<span v-if="hasReplaces(s)" class="pfn-muted">
					{{ __("(instead of {0})", [s.replaces]) }}</span
				>
				<span class="pfn-muted"> · {{ s.evidence }}</span>
			</span>
			<template v-if="isUsed(s)">
				<span class="pfn-ok">✓ {{ __("Will be used") }}</span>
				<Button
					size="sm"
					variant="subtle"
					:label="__('Undo')"
					:aria-label="__('Undo: {0}', [s.label])"
					@click="emit('use', s.field, false)"
				/>
			</template>
			<Button
				v-else
				size="sm"
				variant="subtle"
				:label="__('Use it')"
				:aria-label="__('Use it: {0}', [s.label])"
				@click="useSuggestion(s)"
			/>
			<template v-if="s.can_save_default && s.master">
				<span v-if="state[s.pattern] === 'saved'" class="pfn-ok"
					>✓ {{ __("Saved as default") }}</span
				>
				<span v-else-if="state[s.pattern] === 'confirm'" class="pfn-confirm">
					{{ __("Set as default on {0}?", [masterLabel(s)]) }}
					<Button size="sm" variant="solid" :label="__('Confirm')" @click="save(s)" />
					<Button
						size="sm"
						variant="subtle"
						:label="__('Cancel')"
						@click="state[s.pattern] = null"
					/>
				</span>
				<Button
					v-else-if="state[s.pattern] === 'saving'"
					size="sm"
					variant="solid"
					:label="__('Confirm')"
					:loading="true"
				/>
				<Button
					v-else
					size="sm"
					variant="subtle"
					:label="__('Save as default')"
					:aria-label="__('Save as default: {0}', [s.label])"
					@click="state[s.pattern] = 'confirm'"
				/>
			</template>
			<span
				v-if="
					typeof state[s.pattern] === 'string' && state[s.pattern].startsWith('error:')
				"
				class="pfn-err"
				role="alert"
				>{{ state[s.pattern].slice(6) }}</span
			>
		</div>
		<div v-if="copied" class="pfn-row">
			<span class="pfn-text">
				<FeatherIcon name="file-text" class="pfn-ico" aria-hidden="true" />
				<b>{{ __("Copied from last {0} {1}", [copied.doctype, copied.source]) }}</b>
				<span class="pfn-muted">: {{ copied.fields.join(", ") }}</span>
			</span>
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
.pfn-ico {
	display: inline-block;
	width: 14px;
	height: 14px;
	margin-right: 4px;
	vertical-align: -2px;
	color: var(--ink-gray-6, #6b6b6b);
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
</style>
