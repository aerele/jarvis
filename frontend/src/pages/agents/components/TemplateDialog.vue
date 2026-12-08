<template>
	<Dialog
		:modelValue="modelValue"
		:options="{ title: template ? template.template_name : '', size: 'lg' }"
		@update:modelValue="(v) => emit('update:modelValue', v)"
	>
		<template #body-content>
			<div v-if="loading" class="text-sm text-ink-gray-7">Loading…</div>
			<ErrorMessage v-else-if="error" :message="error" />
			<!-- Scrolls inside the dialog as the agent settings do, so the buttons stay in reach -->
			<div
				v-else-if="view"
				class="flex max-h-[60vh] flex-col gap-4 overflow-y-auto px-1 pb-1"
				data-template-view
			>
				<div class="flex flex-col gap-1">
					<div class="flex items-center gap-2 text-p-sm text-ink-gray-7">
						<span>v{{ view.version }}</span>
						<span v-if="!view.mine && view.by" data-by>by {{ view.by }}</span>
						<Badge
							variant="subtle"
							theme="gray"
							:label="view.visibility === 'Shared' ? 'Shared' : 'Only you'"
						/>
					</div>
					<p v-if="view.summary" class="text-p-base text-ink-gray-9">
						{{ view.summary }}
					</p>
				</div>

				<!-- What this person cannot reach (the server's own lines). Copies the connector-actions
				     block below: the orange badge. Use stays on: it is a heads-up, not a lock. -->
				<section v-if="warnings.length" data-part="warnings" class="flex flex-col gap-1">
					<div class="flex items-center justify-between text-p-base text-ink-gray-8">
						<span>Before you use it</span>
						<Badge
							data-warnings-badge
							label="Check your access"
							theme="orange"
							variant="subtle"
							size="sm"
						/>
					</div>
					<ul class="list-disc pl-5 text-p-base text-ink-gray-8">
						<li v-for="line in warnings" :key="line" data-warning>{{ line }}</li>
					</ul>
					<p class="text-p-sm text-ink-gray-7">
						Ask your administrator for access, then use it.
					</p>
				</section>

				<section v-if="questions.length" data-part="questions" class="flex flex-col gap-1">
					<h3 class="text-sm text-ink-gray-7">Questions it asks</h3>
					<div class="divide-y divide-outline-gray-1 rounded-xl bg-surface-gray-1">
						<div v-for="q in questions" :key="q.key" data-question class="px-4 py-3">
							<div class="text-base text-ink-gray-9">{{ q.text }}</div>
							<div class="text-p-sm text-ink-gray-7">
								{{ TYPE_WORDS[q.type] || q.type
								}}<template v-if="(q.choices || []).length">
									: {{ q.choices.join(", ") }}</template
								>
							</div>
						</div>
					</div>
				</section>

				<section v-if="routines.length" data-part="routines" class="flex flex-col gap-1">
					<h3 class="text-sm text-ink-gray-7">Routines</h3>
					<div class="divide-y divide-outline-gray-1 rounded-xl bg-surface-gray-1">
						<div v-for="r in routines" :key="r.key" data-routine class="px-4 py-3">
							<div class="text-base text-ink-gray-9">{{ r.title }}</div>
							<div class="text-p-sm text-ink-gray-7">{{ whenOf(r) }}</div>
						</div>
					</div>
				</section>

				<section
					v-if="can.length || actions.length"
					data-part="can"
					class="flex flex-col gap-1"
				>
					<h3 class="text-sm text-ink-gray-7">What it can do</h3>
					<ul v-if="can.length" class="list-disc pl-5 text-p-base text-ink-gray-8">
						<li v-for="line in can" :key="line">{{ line }}</li>
					</ul>
					<!-- As the agent card (PendingCard): connector actions carry the orange badge -->
					<template v-if="actions.length">
						<div class="flex items-center justify-between text-p-base text-ink-gray-8">
							<span>Connector actions</span>
							<Badge
								data-can-change
								label="Can change or send"
								theme="orange"
								variant="subtle"
								size="sm"
							/>
						</div>
						<ul class="list-disc pl-5 text-p-base text-ink-gray-8">
							<li v-for="line in actions" :key="line">{{ line }}</li>
						</ul>
					</template>
				</section>

				<!-- As the agent card (PendingCard): the apps with their names, then the tools by kind -->
				<section v-if="appRows.length" data-part="apps" class="flex flex-col gap-1">
					<h3 class="text-sm text-ink-gray-7">Apps</h3>
					<ul class="list-disc pl-5 text-p-base text-ink-gray-8">
						<li v-for="a in appRows" :key="a.key" data-app>{{ a.label || a.key }}</li>
					</ul>
				</section>

				<section v-if="groupRows.length" data-part="tools" class="flex flex-col gap-1">
					<h3 class="text-sm text-ink-gray-7">What it can do</h3>
					<template v-for="g in groupRows" :key="g.key">
						<div class="flex items-center justify-between text-p-base text-ink-gray-8">
							<span>{{ g.label }}</span>
							<Badge
								v-if="g.key === 'write'"
								data-can-change
								label="Can change or send"
								theme="orange"
								variant="subtle"
								size="sm"
							/>
						</div>
						<ul class="list-disc pl-5 text-p-base text-ink-gray-8">
							<li v-for="t in g.items" :key="t" data-tool>{{ t }}</li>
						</ul>
					</template>
				</section>

				<section v-if="skills.length" data-part="skills" class="flex flex-col gap-1">
					<h3 class="text-sm text-ink-gray-7">Skills</h3>
					<div class="divide-y divide-outline-gray-1 rounded-xl bg-surface-gray-1">
						<div v-for="s in skills" :key="s.name" data-skill class="px-4 py-3">
							<div class="text-base text-ink-gray-9">{{ s.name }}</div>
							<div v-if="s.description" class="text-p-sm text-ink-gray-7">
								{{ s.description }}
							</div>
						</div>
					</div>
				</section>

				<!-- The brief: whoever installs a template can read it. Folded for a person who is
				     not the owner (the fold copies "More options" of the agent settings). -->
				<section v-if="instructions" data-part="instructions" class="flex flex-col gap-1">
					<div class="flex items-center justify-between">
						<h3 class="text-sm text-ink-gray-7">Instructions</h3>
						<Button
							v-if="!view.mine"
							variant="ghost"
							data-instructions-toggle
							:label="instructionsOpen ? 'Hide' : 'Show'"
							:iconLeft="instructionsOpen ? 'chevron-down' : 'chevron-right'"
							:aria-expanded="instructionsOpen ? 'true' : 'false'"
							@click="instructionsOpen = !instructionsOpen"
						/>
					</div>
					<p
						v-if="view.mine || instructionsOpen"
						data-instructions-text
						class="whitespace-pre-wrap rounded-xl bg-surface-gray-1 px-4 py-3 text-p-base text-ink-gray-8"
					>
						{{ instructions }}
					</p>
				</section>

				<p
					v-if="view.mine && view.residual"
					data-residual
					class="text-p-sm text-ink-gray-7"
				>
					{{ view.residual }}
				</p>
			</div>
		</template>
		<template #actions>
			<div class="flex justify-end gap-2">
				<Button label="Close" @click="emit('update:modelValue', false)" />
				<Button
					v-if="template && template.mine"
					label="Share"
					data-share
					@click="emit('share', template)"
				/>
				<Button
					variant="solid"
					label="Use"
					data-use
					:disabled="!template"
					@click="emit('use', template)"
				/>
			</div>
		</template>
	</Dialog>
</template>

<script setup>
// The read view of a template (U8): what get_template returns for this person. Read only.
// "warnings" (plain lines from the server: a record type a routine works on that this person
// cannot open) show first, with the orange badge of the connector actions.
// The questions, routines, what it can do and the instructions are shown for everyone who can see
// the template (the instructions folded for a person who is not the owner); the fixed residual
// line is about sharing, so only its owner sees it. Use hands the sentence to the chat (the list does it);
// Share is the owner's.
import { computed, ref, watch } from "vue";
import { Badge, Button, Dialog, ErrorMessage } from "frappe-ui";
import * as api from "@/api/agentsFramework";
import { errMessage } from "@/lib/errors";
import { templateRoutineWhen } from "@/lib/agentTemplateWhen";

const props = defineProps({
	modelValue: { type: Boolean, default: false },
	// the card of the row that was opened
	template: { type: Object, default: null },
});
const emit = defineEmits(["update:modelValue", "use", "share"]);

const TYPE_WORDS = {
	number: "A number",
	text: "Some text",
	choice: "One of a list",
	yesno: "Yes or no",
	link: "A record",
};

const view = ref(null);
const loading = ref(false);
const error = ref("");
const instructionsOpen = ref(false);

const agent = computed(() => (view.value && view.value.agent) || {});
const questions = computed(() => (view.value && view.value.questions) || []);
const routines = computed(() => (view.value && view.value.routines) || []);
const skills = computed(() => (view.value && view.value.skills) || []);
const warnings = computed(() => (view.value && view.value.warnings) || []);
const appRows = computed(() => (view.value && view.value.apps) || []);
const GROUPS = [
	["read", "Reads"],
	["write", "Changes or sends"],
	["files", "Makes files"],
	["routines", "Adds routines"],
];
const groupRows = computed(() => {
	const g = (view.value && view.value.tool_groups) || {};
	return GROUPS.filter(([k]) => (g[k] || []).length).map(([k, label]) => ({
		key: k,
		label,
		items: g[k],
	}));
});
const instructions = computed(() => agent.value.instructions || "");
const whenOf = templateRoutineWhen;

// The apps, then an older agent's own tool list as one line: the agent settings say "A custom
// set of N tools" (jarvis/agents/card.py ability_view), never the tool ids.
const can = computed(() => {
	const a = agent.value;
	const n = (a.tools || []).length;
	return [
		...(appRows.value.length ? [] : (a.apps || []).map((x) => `Uses ${x}`)),
		...(n ? [`A custom set of ${n} tool${n === 1 ? "" : "s"}`] : []),
	];
});
// The connector actions, as the agent card lists them ("app: action").
const actions = computed(() =>
	(agent.value.connector_actions || []).map((x) => `${x.app}: ${x.action}`)
);

let run = 0;
async function load() {
	const mine = ++run;
	view.value = null;
	error.value = "";
	instructionsOpen.value = false;
	loading.value = true;
	try {
		const res = await api.getTemplate(props.template.name);
		if (mine === run) view.value = res;
	} catch (e) {
		if (mine === run) error.value = errMessage(e);
	} finally {
		if (mine === run) loading.value = false;
	}
}

watch(
	() => props.modelValue,
	(open) => {
		if (open && props.template) load();
	},
	{ immediate: true }
);
</script>
