<template>
	<div class="flex flex-col gap-4" data-step="match">
		<p class="text-p-base text-ink-gray-7">
			Pick where your agent starts. You keep everything you set up so far.
		</p>
		<p
			v-if="atCap"
			class="rounded-xl bg-surface-gray-2 p-4 text-p-base text-ink-gray-8"
			data-at-cap
		>
			You already have {{ limit }} agents, the most one person can have. Pick one of them to
			add this work to.
		</p>
		<p v-if="!offers" class="flex items-center gap-2 text-p-base text-ink-gray-7">
			<LoadingIndicator class="size-4" /> Looking for a good start.
		</p>
		<div v-else class="flex flex-col gap-2" role="radiogroup" aria-label="Start from">
			<button
				v-for="a in agents"
				:key="a.name"
				type="button"
				role="radio"
				:aria-checked="pick === 'agent:' + a.name"
				class="choice"
				:class="pick === 'agent:' + a.name ? 'choice-on' : ''"
				data-choice="agent"
				@click="chooseAgent(a)"
			>
				<div class="min-w-0 flex-1">
					<div class="text-base font-medium text-ink-gray-9">
						Add to {{ a.agent_name }}
					</div>
					<div class="text-p-sm text-ink-gray-7">
						You already have this agent.<template v-if="coversOf(a)">
							It does {{ coversOf(a) }}.</template
						><template v-if="alsoOf(a)">
							It also helps in chat with {{ alsoOf(a) }}.</template
						>
					</div>
				</div>
				<span
					class="dot"
					:class="{ 'dot-on': pick === 'agent:' + a.name }"
					aria-hidden="true"
				/>
			</button>
			<template v-for="t in atCap ? [] : shown" :key="t.template">
				<button
					type="button"
					role="radio"
					:aria-checked="pick === t.template"
					class="choice"
					:class="pick === t.template ? 'choice-on' : ''"
					data-choice="template"
					@click="choose(t.template)"
				>
					<div class="min-w-0 flex-1">
						<div class="flex items-center gap-2">
							<span class="text-base font-medium text-ink-gray-9">{{
								titleOf(t)
							}}</span>
							<Badge v-if="t.best_fit" theme="green" label="Best fit" />
						</div>
						<div v-if="descOf(t)" class="text-p-sm text-ink-gray-7">
							{{ descOf(t) }}
						</div>
					</div>
					<span
						class="dot"
						:class="{ 'dot-on': pick === t.template }"
						aria-hidden="true"
					/>
				</button>
				<!-- the chosen template's questions sit right below it -->
				<div
					v-if="pick === t.template && questions.length"
					class="flex flex-col gap-3 rounded-xl bg-surface-gray-2 p-4"
					data-questions
				>
					<div class="text-base font-medium text-ink-gray-9">
						{{ questions.length }}
						{{ questions.length === 1 ? "question" : "questions" }} from
						{{ titleOf(t) }}
					</div>
					<FormControl
						v-for="q in questions"
						:key="q.key"
						:type="kindOf(q)"
						:label="q.text"
						:options="(q.choices || []).map((c) => ({ label: String(c), value: c }))"
						:modelValue="tmpl[q.key]"
						@update:modelValue="(v) => (tmpl[q.key] = v)"
					/>
				</div>
			</template>
			<Button
				v-if="!atCap && more"
				class="self-start"
				variant="subtle"
				label="Browse all templates"
				data-browse-templates
				@click="emit('browse')"
			/>
			<button
				v-if="!atCap"
				type="button"
				role="radio"
				:aria-checked="pick === ''"
				class="choice"
				:class="pick === '' ? 'choice-on' : ''"
				data-choice="blank"
				@click="choose('')"
			>
				<div class="min-w-0 flex-1">
					<div class="text-base font-medium text-ink-gray-9">Start from scratch</div>
					<div class="text-p-sm text-ink-gray-7">Only what you set up here.</div>
				</div>
				<span class="dot" :class="{ 'dot-on': pick === '' }" aria-hidden="true" />
			</button>
			<p v-if="atCap" class="text-p-sm text-ink-gray-7" data-cap-hint>
				To make a new agent, delete one first.
			</p>
		</div>
	</div>
</template>

<script setup>
// Step 4, Start from: only what fits her work: her agents and templates that do this work (at most
// three of each), a link to all templates, and "Start from scratch". Nothing fits: the dialog skips
// this step (it never shows an empty list).
// A chosen template's questions show right below it; Next saves the answers with `save()`.
import { computed, reactive, ref, watch } from "vue";
import { Badge, Button, FormControl, LoadingIndicator } from "frappe-ui";

const props = defineProps({
	setup: { type: Object, required: true },
	offers: { type: Object, default: null },
	questions: { type: Array, default: () => [] },
	busy: Boolean,
	// she has the most agents one person can have: only "Add to" is open
	atCap: Boolean,
	limit: { type: Number, default: 0 },
	// a start was already chosen (this visit or saved): only then does blank show as picked
	chosen: Boolean,
});
const emit = defineEmits(["choose", "choose-agent", "save", "browse"]);

const agents = computed(() => (props.offers && props.offers.agents) || []);
// A template shows its title and one line, never its id. "Best fit" shows only when the server
// scored the template against the ticked parts (`best_fit`); with no score there is no tag.
const titleOf = (t) => t.title || t.name || "Template";
const descOf = (t) => t.description || t.summary || "";
const templates = computed(() => (props.offers && props.offers.templates) || []);
// The server sends only templates that fit her work (at most three) and the picked one (a template
// chosen on the Templates page, fit or not): the rest are behind "Browse all templates".
const TOP = 3;
const shown = computed(() =>
	templates.value.filter((t, i) => i < TOP || t.template === props.setup.template)
);
const more = computed(() => !!(props.offers && (props.offers.has_templates || templates.value.length)));
// null = nothing picked yet, "" = blank, a template id, or "agent:<name>"
const pick = ref(props.setup.template || (props.chosen ? "" : null));
const coversOf = (a) => (Array.isArray(a.covers) ? a.covers.join(", ") : a.covers || "");
const alsoOf = (a) => (Array.isArray(a.also) ? a.also.join(", ") : a.also || "");
const tmpl = reactive({ ...((props.setup.answers || {}).template || {}) });
watch(
	() => props.questions,
	(qs) =>
		qs.forEach((q) => {
			if (tmpl[q.key] === undefined && q.default !== undefined) tmpl[q.key] = q.default;
		}),
	{ immediate: true },
);

// Scratch is the only start on offer: pick it, so Next is open and the screen says so.
watch(
	() => props.offers,
	(o) => {
		if (
			o &&
			pick.value === null &&
			!props.atCap &&
			!agents.value.length &&
			!templates.value.length
		)
			choose("");
	},
	{ immediate: true },
);

const kindOf = (q) =>
	q.type === "choice"
		? "select"
		: q.type === "yesno"
			? "checkbox"
			: q.type === "number"
				? "number"
				: "text";

function chooseAgent(a) {
	pick.value = "agent:" + a.name;
	emit("choose-agent", a);
}
function choose(t) {
	pick.value = t;
	emit("choose", t);
}
function save() {
	const answers = {};
	props.questions.forEach((q) => tmpl[q.key] !== undefined && (answers[q.key] = tmpl[q.key]));
	emit("save", answers);
}
defineExpose({ save });
</script>

<style scoped>
.choice {
	display: flex;
	align-items: center;
	gap: 12px;
	text-align: left;
	padding: 14px 16px;
	border-radius: 12px;
	background: var(--surface-gray-2, #f3f3f3);
}
.choice-on {
	box-shadow: inset 0 0 0 1.5px var(--ink-gray-9, #171717);
}
.dot {
	flex-shrink: 0;
	width: 16px;
	height: 16px;
	border-radius: 9999px;
	box-shadow: inset 0 0 0 1.5px var(--outline-gray-4, #b0b0b0);
}
.dot-on {
	box-shadow: inset 0 0 0 5px var(--ink-gray-9, #171717);
}
</style>
