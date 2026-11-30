<template>
	<Dialog
		:modelValue="modelValue"
		:options="{ title: preparing || timedOut ? 'New agent' : TITLES[step - 1], size: 'sm' }"
		@update:modelValue="(v) => emit('update:modelValue', v)"
	>
		<template #body-content>
			<div v-if="preparing" class="flex items-center gap-3 py-4 text-p-base text-ink-gray-7">
				<JvSpinner />
				<span>Getting the agent ready</span>
			</div>
			<div v-else-if="timedOut" class="flex flex-col gap-2 py-2 text-p-base text-ink-gray-7">
				<span>Your agent is created, but it is not ready yet.</span>
			</div>
			<div v-else class="flex flex-col gap-4">
				<AgentLookFields v-if="step === 1" v-model:shape="shape" v-model:color="color">
					<FormControl
						type="text"
						label="Name"
						placeholder="e.g. Overdue invoices"
						:modelValue="name"
						@update:modelValue="(v) => (name = v)"
						@keydown.enter="next"
					/>
				</AgentLookFields>

				<template v-else-if="step === 2">
					<FormControl
						type="textarea"
						:rows="5"
						placeholder="Describe what this agent should do for you."
						:modelValue="job"
						@update:modelValue="(v) => (job = v)"
					/>
					<div class="flex flex-wrap gap-2">
						<Button
							v-for="s in JOB_STARTERS"
							:key="s.label"
							:label="s.label"
							@click="job = s.text"
						/>
					</div>
				</template>

				<template v-else>
					<AgentAbilityChoice v-model="ability" />
					<div
						v-if="computerOffered"
						class="flex items-center gap-3"
						data-computer-switch
					>
						<Switch
							:modelValue="computer"
							@update:modelValue="(v) => (computer = !!v)"
						/>
						<span class="text-p-base text-ink-gray-8">Give this agent a computer</span>
					</div>
				</template>

				<ErrorMessage :message="error" />
			</div>
		</template>
		<template #actions>
			<div class="flex justify-end gap-2">
				<template v-if="preparing">
					<Button label="Close" @click="emit('update:modelValue', false)" />
				</template>
				<template v-else-if="timedOut">
					<Button label="Close" @click="emit('update:modelValue', false)" />
					<Button variant="solid" label="Try again" @click="openThread" />
				</template>
				<template v-else>
					<Button v-if="step > 1" label="Back" @click="step--" />
					<Button v-else label="Cancel" @click="emit('update:modelValue', false)" />
					<Button v-if="step < 3" variant="solid" label="Next" @click="next" />
					<Button
						v-else
						variant="solid"
						label="Create"
						:loading="saving"
						@click="create"
					/>
				</template>
			</div>
		</template>
	</Dialog>
</template>

<script setup>
// New agent: a short wizard in one Dialog. Step 1 name and look (a live preview, shape tiles,
// colour swatches), step 2 the job, step 3 what it may do. There is no step counter. Create makes the agent and opens its own thread; while the agent is still
// syncing the dialog says "Getting the agent ready" and asks again every 3 s.
import { onBeforeUnmount, ref, watch } from "vue";
import { useRouter } from "vue-router";
import { Button, Dialog, ErrorMessage, FormControl, Switch } from "frappe-ui";
import JvSpinner from "@/components/JvSpinner.vue";
import * as api from "@/api/agentsFramework";
import { startUserAgentChat } from "@/api/userAgents";
import { DEFAULT_ABILITY, JOB_STARTERS } from "@/lib/agentAbility";
import { AVATAR_COLORS, AVATAR_SHAPES } from "@/lib/agentAvatar";
import { openAgentThread } from "@/lib/agentThread";
import { waitForAgentChat } from "@/lib/agentStartLoop";
import { errMessage } from "@/lib/errors";
import AgentAbilityChoice from "./AgentAbilityChoice.vue";
import AgentLookFields from "./AgentLookFields.vue";

const props = defineProps({ modelValue: { type: Boolean, default: false } });
const emit = defineEmits(["update:modelValue", "created"]);

const TITLES = ["Name and look", "What is its job?", "What may it do?"];
const router = useRouter();

const step = ref(1);
const name = ref("");
const shape = ref(AVATAR_SHAPES[0].value);
const color = ref(AVATAR_COLORS[0].value);
const job = ref("");
const ability = ref(DEFAULT_ABILITY);
const computer = ref(true);
// the site offers a computer (get_agent_limits.computer_available); the switch shows only then
const computerOffered = ref(false);
const saving = ref(false);
const error = ref("");
const preparing = ref(false);
const timedOut = ref(false);
let created = null;
let run = 0; // a newer wait, or a closed dialog, ends the running one

watch(
	() => props.modelValue,
	(open) => {
		if (!open) {
			run++;
			return;
		}
		step.value = 1;
		name.value = "";
		shape.value = AVATAR_SHAPES[0].value;
		color.value = AVATAR_COLORS[0].value;
		job.value = "";
		ability.value = DEFAULT_ABILITY;
		computer.value = true;
		loadOffer();
		error.value = "";
		preparing.value = false;
		timedOut.value = false;
		created = null;
	}
);
onBeforeUnmount(() => run++);

async function loadOffer() {
	try {
		const lim = await api.getAgentLimits();
		computerOffered.value = !!(lim && lim.computer_available);
	} catch {
		computerOffered.value = false;
	}
}
if (props.modelValue) loadOffer();

function next() {
	if (step.value === 1 && !name.value.trim()) {
		error.value = "Give your agent a name.";
		return;
	}
	error.value = "";
	step.value++;
}

async function create() {
	saving.value = true;
	error.value = "";
	try {
		created = await api.createAgent({
			agent_name: name.value.trim(),
			avatar_shape: shape.value,
			avatar_color: color.value,
			job: job.value.trim(),
			ability: ability.value,
			enabled: 1,
			// the switch is only sent where the site offers a computer
			...(computerOffered.value ? { computer: computer.value } : {}),
		});
	} catch (e) {
		error.value = errMessage(e);
		return;
	} finally {
		saving.value = false;
	}
	emit("created", created);
	openThread();
}

// The agent's own thread: now, or as soon as the agent is ready.
async function openThread() {
	const mine = ++run;
	timedOut.value = false;
	preparing.value = true;
	const opened = await waitForAgentChat(
		async () => {
			try {
				const res = await startUserAgentChat(created.name);
				if (mine !== run) return true; // the dialog was closed: stop quietly
				// Close first, then route: the thread's page swaps the frame around the dialog, and an
				// open dialog caught in that swap comes back empty on top of the new thread.
				emit("update:modelValue", false);
				openAgentThread(router, res);
				return true;
			} catch {
				return false;
			}
		},
		{ shouldStop: () => mine !== run }
	);
	if (mine !== run) return;
	preparing.value = false;
	if (opened) emit("update:modelValue", false);
	else timedOut.value = true;
}
</script>
