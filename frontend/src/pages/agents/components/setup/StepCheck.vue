<template>
	<div class="flex flex-col gap-4" data-step="check">
		<p
			v-if="!gate && !edit"
			class="flex items-center gap-2 text-p-base text-ink-gray-7"
			data-checking
		>
			<LoadingIndicator class="size-4" /> Checking everything.
		</p>
		<div v-else-if="edit" class="flex flex-col gap-3" data-edit-changes>
			<p class="text-p-base text-ink-gray-7">
				{{
					edit.changes.length ? `Save to change ${edit.agent_name}.` : "Nothing changed."
				}}
			</p>
			<div
				v-if="edit.changes.length"
				class="divide-y divide-outline-gray-1 rounded-xl bg-surface-gray-2"
			>
				<div
					v-for="c in edit.changes"
					:key="c"
					class="px-4 py-3 text-base text-ink-gray-9"
					data-change
				>
					{{ c }}
				</div>
			</div>
		</div>
		<template v-else>
			<p class="text-p-base text-ink-gray-7">
				{{
					blockers.length
						? addTo && !plan.length
							? "Nothing new to add yet."
							: `${blockers.length} ${
									blockers.length === 1 ? "thing" : "things"
							  } to fix first`
						: addTo
						? `Everything is ready. Check it, then add it to ${addTo.agent_name}.`
						: "Everything is ready. Check it, then create your agent."
				}}
			</p>
			<div class="divide-y divide-outline-gray-1 rounded-xl bg-surface-gray-2" data-checks>
				<div
					v-for="(r, i) in blockers"
					:key="r.id || i"
					class="flex flex-wrap items-center gap-x-3 gap-y-2 px-4 py-3"
					data-blocker
				>
					<FeatherIcon name="alert-circle" class="size-4 shrink-0 text-ink-red-3" />
					<span class="min-w-0 flex-1 basis-48 text-base text-ink-gray-9">{{
						text(r)
					}}</span>
					<Button
						v-if="r.app_connect"
						variant="solid"
						:label="`Connect ${r.app_connect.label}`"
						:loading="connecting === connectKey(r.app_connect)"
						:disabled="busy"
						@click="emit('connect', r.app_connect)"
					/>
					<Button
						v-else-if="r.step"
						variant="subtle"
						:label="`Go to ${STEP_NAMES[r.step - 1] || 'the step'}`"
						@click="emit('goto', r.step)"
					/>
				</div>
				<div
					v-for="(r, i) in passed"
					:key="r.id || i"
					class="flex items-center gap-3 px-4 py-3"
				>
					<FeatherIcon name="check" class="size-4 shrink-0 text-ink-green-3" />
					<span class="min-w-0 flex-1 text-base text-ink-gray-9">{{ text(r) }}</span>
				</div>
			</div>

			<div v-if="knows.length" class="flex flex-col gap-2" data-knows>
				<div class="text-base font-medium text-ink-gray-9">What it knows</div>
				<div class="flex flex-wrap gap-1.5">
					<Badge v-for="k in knows" :key="k" theme="gray" variant="subtle" :label="k" />
				</div>
				<p class="text-p-sm text-ink-gray-7">
					Picked from the work you described. Add more later in Add-ons.
				</p>
			</div>

			<div v-if="info.length" class="flex flex-col gap-2">
				<div class="text-base font-medium text-ink-gray-9">What it will not do yet</div>
				<div class="divide-y divide-outline-gray-1 rounded-xl bg-surface-gray-2" data-info>
					<div v-for="(r, i) in info" :key="i" class="flex items-start gap-3 px-4 py-3">
						<FeatherIcon name="info" class="mt-0.5 size-4 shrink-0 text-ink-gray-6" />
						<div class="min-w-0">
							<div v-if="r.title" class="text-base text-ink-gray-9">
								{{ r.title }}
							</div>
							<div class="text-base text-ink-gray-8">{{ text(r) }}</div>
						</div>
					</div>
				</div>
			</div>

			<div v-if="plan.length" class="flex flex-col gap-2">
				<div class="flex flex-wrap items-center justify-between gap-x-3">
					<span class="text-base font-medium text-ink-gray-9">
						{{ addTo ? "New routines to add" : "Routines it will run" }}
					</span>
					<span class="text-p-sm text-ink-gray-7">Turn off what you do not want</span>
				</div>
				<div class="divide-y divide-outline-gray-1 rounded-xl bg-surface-gray-2" data-plan>
					<div
						v-for="r in plan"
						:key="r.key"
						class="flex flex-wrap items-center gap-x-3 gap-y-2 px-4 py-3"
						:data-routine="r.key"
					>
						<FeatherIcon name="clock" class="size-4 shrink-0 text-ink-gray-6" />
						<div class="min-w-0 flex-1 basis-40">
							<div class="text-base text-ink-gray-9">{{ r.title }}</div>
							<div
								v-if="routineSub(r)"
								class="text-p-sm text-ink-gray-7"
								data-routine-sub
							>
								{{ routineSub(r) }}
							</div>
						</div>
						<Select
							v-if="(r.when_options || []).length"
							class="w-44"
							size="sm"
							:options="r.when_options"
							:modelValue="r.when"
							:disabled="busy"
							@update:modelValue="(v) => emit('plan', r.key, { when: v })"
						/>
						<Switch
							:modelValue="!!r.enabled"
							:disabled="busy"
							:aria-label="`Run ${r.title}`"
							@update:modelValue="(v) => emit('plan', r.key, { enabled: !!v })"
						/>
					</div>
				</div>
			</div>

			<div v-if="already.length" class="flex flex-col gap-2" data-already>
				<div class="text-base font-medium text-ink-gray-9">
					Already on {{ already[0].existing }}
				</div>
				<div class="divide-y divide-outline-gray-1 rounded-xl bg-surface-gray-2">
					<div
						v-for="r in already"
						:key="r.key"
						class="flex items-center gap-3 px-4 py-3"
						:data-existing="r.key"
					>
						<FeatherIcon name="check" class="size-4 shrink-0 text-ink-gray-6" />
						<span class="min-w-0 flex-1 text-base text-ink-gray-8">{{ r.title }}</span>
					</div>
				</div>
			</div>

			<p class="text-p-sm text-ink-gray-7" data-next>
				Next: it practises on your real records usually in under a minute. Then you try it
				and put it live.
			</p>
		</template>
	</div>
</template>

<script setup>
// Step 6, Final check: blockers first (with Connect or Answer), what it will not do yet, and the
// routines with a time and an on/off switch. Create lives in the dialog footer; it is off while
// any blocker is left. Every field the backend adds late (info, plan, step, app_connect) is optional.
import { computed } from "vue";
import { STEP_NAMES, connectKey } from "./steps";
import { Badge, Button, FeatherIcon, LoadingIndicator, Select, Switch } from "frappe-ui";

const props = defineProps({
	setup: { type: Object, required: true },
	busy: Boolean,
	// the key of the row whose Connect is running (see connectKey)
	connecting: { type: String, default: "" },
	// adding to one of her agents: {name, agent_name}
	addTo: { type: Object, default: null },
	// changing the rules of an agent: {agent_name, changes: [words]}
	edit: { type: Object, default: null },
	// titles of the stacks (what the agent knows) picked from her work; none: the section is hidden
	stacks: { type: Array, default: () => [] },
});
const emit = defineEmits(["connect", "goto", "plan"]);

const knows = computed(() => (props.stacks || []).filter(Boolean));
const gate = computed(() =>
	props.setup.gate && "passed" in props.setup.gate ? props.setup.gate : null
);
const hard = computed(() => (gate.value && gate.value.hard) || []);
const blockers = computed(() => hard.value.filter((r) => r.ok !== true));
// Rows the server marks trivial (quiet) stay out of the list.
const passed = computed(() => hard.value.filter((r) => r.ok === true && !r.quiet));
const info = computed(() => (gate.value && gate.value.info) || []);
// A row whose work the target agent already has a routine for is only named, never switched.
const plan = computed(() => (props.setup.routine_plan || []).filter((r) => !r.existing));
const already = computed(() => (props.setup.routine_plan || []).filter((r) => r.existing));
// Schedule words and the condition. A row with a time Select already shows the time there, so the
// line then holds the condition only (the same words twice read as a duplicate).
function routineSub(r) {
	const hasSelect = (r.when_options || []).length > 0;
	return [hasSelect ? "" : r.when_words, r.condition].filter(Boolean).join(" · ");
}
const text = (r) => r.message || r.words || (typeof r === "string" ? r : "");
</script>
