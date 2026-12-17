<template>
	<!-- Stacks: what this agent gets from outside (M-139). The owner adds, switches off, removes
	     and updates; nothing updates by itself. Others get no stacks in the DTO, so see nothing. -->
	<div
		v-if="pins.length || agent.is_owner"
		data-section="stacks"
		class="flex flex-col gap-2"
	>
		<div class="px-1">
			<span class="text-sm text-ink-gray-7">Stacks</span>
		</div>
		<div
			v-if="pins.length"
			class="divide-y divide-outline-gray-1 rounded-xl bg-surface-gray-2"
		>
			<div
				v-for="p in pins"
				:key="p.stack"
				:data-stack="p.stack"
				class="flex items-center gap-3 px-4 py-3"
			>
				<FeatherIcon name="layers" class="size-4 shrink-0 text-ink-gray-7" />
				<div class="min-w-0 flex-1">
					<div class="flex items-center gap-2">
						<span class="truncate text-base text-ink-gray-9">{{ p.stack_name }}</span>
						<span class="text-p-sm text-ink-gray-7">{{ p.version }}</span>
						<Badge
							v-if="p.state === 'off'"
							label="Off"
							theme="gray"
							variant="subtle"
						/>
						<Badge
							v-else-if="p.state === 'unavailable'"
							label="Unavailable"
							theme="orange"
							variant="subtle"
						/>
					</div>
					<div
						v-if="p.state === 'unavailable' && p.problem_message"
						data-problem
						class="text-p-sm text-ink-gray-7"
					>
						{{ p.problem_message }}
					</div>
					<div
						v-if="(p.skills || []).length"
						data-stack-skills
						class="text-p-sm text-ink-gray-7"
					>
						{{ p.skills.map((s) => s.name).join(", ") }}
					</div>
				</div>
				<template v-if="agent.is_owner">
					<Button
						v-if="p.update_available && !p.aerele"
						data-update
						:label="'Update to ' + p.latest_version"
						:disabled="busy"
						@click="askUpdate(p)"
					/>
					<Switch
						:label="'Switch ' + p.stack_name"
						:modelValue="p.enabled"
						:disabled="busy"
						@update:modelValue="(v) => toggle(p, v)"
					/>
					<Button
						variant="ghost"
						icon="trash-2"
						label="Remove"
						:disabled="busy"
						data-remove
						@click="remove(p)"
					/>
				</template>
			</div>
		</div>
		<div v-if="agent.is_owner">
			<Button
				data-browse-stacks
				variant="subtle"
				iconLeft="layers"
				label="Browse stacks"
				:disabled="busy"
				@click="browseOpen = true"
			/>
		</div>
		<ErrorMessage :message="error" />

		<StackDirectory
			v-if="agent.is_owner"
			v-model="browseOpen"
			:agent="agent"
			:pins="pins"
			:maxPins="MAX_PINS"
			@pins="(v) => (pins = v)"
		/>

		<!-- An update shows what changes first; the agent changes only after Update. -->
		<Dialog
			v-model="updateOpen"
			:options="{ title: 'Update ' + (updating?.stack_name || ''), size: 'sm' }"
		>
			<template #body-content>
				<ul data-changes class="list-disc pl-5 text-p-base text-ink-gray-8">
					<li v-for="(c, i) in updating?.changes || []" :key="i">{{ c }}</li>
				</ul>
			</template>
			<template #actions>
				<div class="flex justify-end gap-2">
					<Button label="Cancel" @click="updateOpen = false" />
					<Button
						variant="solid"
						data-confirm-update
						:label="'Update to ' + (updating?.latest_version || '')"
						:loading="busy"
						@click="update"
					/>
				</div>
			</template>
		</Dialog>
	</div>
</template>

<script setup>
// The Stacks list of the Abilities tab. The agent DTO carries the owner's pins (agent.stacks);
// every stack endpoint answers the fresh list, which replaces it here. Adding goes through the
// Browse stacks dialog (StackDirectory); this list is the Installed view.
import { ref, watch } from "vue";
import { Badge, Button, Dialog, ErrorMessage, FeatherIcon, Switch } from "frappe-ui";
import * as api from "@/api/agentsFramework";
import { errMessage } from "@/lib/errors";
import StackDirectory from "@/pages/agents/components/StackDirectory.vue";

const MAX_PINS = 6;

const props = defineProps({
	agent: { type: Object, required: true },
});

const pins = ref([...(props.agent.stacks || [])]);
const browseOpen = ref(false);
const busy = ref(false);
const error = ref("");
const updating = ref(null);
const updateOpen = ref(false);

watch(
	() => props.agent.stacks,
	(v) => (pins.value = [...(v || [])]),
);

async function run(call) {
	busy.value = true;
	error.value = "";
	try {
		pins.value = (await call()) || [];
		return true;
	} catch (e) {
		error.value = errMessage(e);
		return false;
	} finally {
		busy.value = false;
	}
}

const toggle = (p, on) =>
	run(() => api.changeAgentStack(props.agent.name, p.stack, { enabled: on ? 1 : 0 }));
const remove = (p) => run(() => api.removeAgentStack(props.agent.name, p.stack));

function askUpdate(p) {
	updating.value = p;
	updateOpen.value = true;
}
async function update() {
	const ok = await run(() =>
		api.changeAgentStack(props.agent.name, updating.value.stack, { version: "latest" }),
	);
	if (ok) updateOpen.value = false;
}
</script>
