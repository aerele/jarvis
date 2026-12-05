<template>
	<Dialog
		:modelValue="modelValue"
		:options="{ title: preparing || timedOut ? 'New agent' : TITLES[step - 1], size: 'sm' }"
		@update:modelValue="(v) => emit('update:modelValue', v)"
	>
		<template #body-content>
			<div class="flex flex-col gap-4">
				<!-- The head, on every step: the face as it will look, and the name as typed. -->
				<div class="flex flex-col items-center gap-2" data-head>
					<AgentAvatar
						data-look-preview
						:avatar="{ shape, color }"
						size="xl"
						:thinking="preparing"
					/>
					<span
						class="text-base font-medium"
						:class="name.trim() ? 'text-ink-gray-9' : 'text-ink-gray-6'"
						data-head-name
						>{{ name.trim() || "Your new agent" }}</span
					>
				</div>

				<p v-if="preparing" class="text-center text-p-base text-ink-gray-7" data-preparing>
					Getting {{ name.trim() }} ready. This takes a few seconds.
				</p>
				<p v-else-if="timedOut" class="text-center text-p-base text-ink-gray-7">
					Your agent is created, but it is not ready yet.
				</p>

				<template v-else>
					<AgentLookFields
						v-if="step === 1"
						v-model:shape="shape"
						v-model:color="color"
						:preview="false"
						card
					>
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
							label="Its job"
							:rows="5"
							placeholder="Describe what this agent should do for you."
							:modelValue="jobText"
							@update:modelValue="(v) => (jobText = v)"
						/>
						<div class="flex flex-col gap-2">
							<span class="text-p-sm text-ink-gray-7">Or start from</span>
							<div class="flex flex-wrap gap-2" data-starters>
								<Button
									v-for="s in JOB_STARTERS"
									:key="s.label"
									:label="s.label"
									:variant="jobText === s.text ? 'subtle' : 'outline'"
									:class="jobText === s.text ? 'ring-1 ring-outline-gray-4' : ''"
									:aria-pressed="jobText === s.text ? 'true' : 'false'"
									:data-selected="jobText === s.text ? 'true' : 'false'"
									class="!rounded-full"
									@click="jobText = s.text"
								/>
							</div>
						</div>
					</template>

					<template v-else>
						<div
							class="divide-y divide-outline-gray-1 rounded-xl bg-surface-gray-2"
							data-ability-lines
						>
							<div
								v-for="(line, i) in ABILITY_LINES"
								:key="line"
								class="flex items-start gap-3 px-4 py-3"
							>
								<FeatherIcon
									:name="i < 2 ? 'check-circle' : 'lock'"
									class="mt-0.5 size-4 shrink-0"
									:class="i < 2 ? 'text-ink-green-3' : 'text-ink-gray-7'"
								/>
								<span class="min-w-0 text-base text-ink-gray-9">{{ line }}</span>
							</div>
						</div>
						<div
							v-if="computerOffered"
							class="rounded-xl bg-surface-gray-2"
							data-computer-switch
						>
							<div class="flex items-center gap-3 px-4 py-3">
								<FeatherIcon
									name="monitor"
									class="size-4 shrink-0 text-ink-gray-7"
								/>
								<div class="min-w-0 flex-1">
									<div class="text-base text-ink-gray-9">Give it a computer</div>
									<div class="text-p-sm text-ink-gray-7">
										A private browser for web tasks.
									</div>
								</div>
								<Switch
									:modelValue="computer"
									@update:modelValue="(v) => (computer = !!v)"
								/>
							</div>
						</div>
						<p class="px-1 text-p-sm text-ink-gray-7">
							You can change all of this later in its settings.
						</p>
					</template>

					<ErrorMessage :message="error" />
				</template>
			</div>
		</template>
		<template #actions>
			<div
				class="-mx-6 -mb-1 flex justify-end gap-2 border-t border-outline-gray-1 px-6 pt-4"
			>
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
// colour swatches), step 2 the job, step 3 what it may do. There is no step counter, and every
// step shows the face and the typed name. Create makes the agent and opens its own thread; while
// the agent is still syncing the dialog says "Getting <name> ready" and asks again every 3 s.
import { onBeforeUnmount, ref, watch } from "vue";
import { useRouter } from "vue-router";
import { Button, Dialog, ErrorMessage, FeatherIcon, FormControl, Switch } from "frappe-ui";
import * as api from "@/api/agentsFramework";
import { startUserAgentChat } from "@/api/userAgents";
import { ABILITY_LINES, JOB_STARTERS } from "@/lib/agentAbility";
import { AVATAR_COLORS, AVATAR_SHAPES } from "@/lib/agentAvatar";
import { openAgentThread } from "@/lib/agentThread";
import { waitForAgentChat } from "@/lib/agentStartLoop";
import { errMessage } from "@/lib/errors";
import AgentAvatar from "./AgentAvatar.vue";
import AgentLookFields from "./AgentLookFields.vue";

const props = defineProps({
	modelValue: { type: Boolean, default: false },
	// a job to start step 2 with (the empty page's starter cards)
	job: { type: String, default: "" },
});
const emit = defineEmits(["update:modelValue", "created"]);

const TITLES = ["Name and look", "What is its job?", "What may it do?"];
const router = useRouter();

const step = ref(1);
const name = ref("");
const shape = ref(AVATAR_SHAPES[0].value);
const color = ref(AVATAR_COLORS[0].value);
const jobText = ref(props.job);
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
		jobText.value = props.job;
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
			job: jobText.value.trim(),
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
