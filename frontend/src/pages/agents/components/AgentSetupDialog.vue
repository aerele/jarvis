<template>
	<Dialog
		:modelValue="modelValue"
		:options="{ title: 'New agent', size: '3xl' }"
		@update:modelValue="(v) => emit('update:modelValue', v)"
	>
		<template #body-content>
			<div class="flex flex-col gap-4">
				<!-- the step header: driven by the server step; earlier steps can be revisited -->
				<div class="flex flex-wrap gap-1" data-steps>
					<Button
						v-for="(label, i) in STEPS"
						:key="label"
						size="sm"
						:label="`${i + 1} ${label}`"
						:variant="cur === i + 1 ? 'subtle' : 'ghost'"
						:disabled="!setup || i + 1 > reached"
						:data-step-tab="i + 1"
						@click="cur = i + 1"
					/>
				</div>

				<p v-if="!setup && !error" class="text-p-base text-ink-gray-7">Getting ready.</p>
				<template v-else-if="setup">
					<StepReadYou v-if="cur === 1" :setup="setup" :busy="busy" @read="act(api.readYou, 2)" />
					<StepDay
						v-else-if="cur === 2"
						:setup="setup"
						:busy="busy"
						@propose="(t) => act(api.proposeParts, 2, t)"
						@next="onParts"
					/>
					<StepFlows v-else-if="cur === 3" :setup="setup" :busy="busy" @save="onFlows" />
					<StepMatch
						v-else-if="cur === 4"
						:key="offers ? 'ready' : 'wait'"
						:setup="setup"
						:offers="offers"
						:busy="busy"
						@choose="(t) => act(api.chooseTemplate, 5, t)"
					/>
					<StepQuestions
						v-else-if="cur === 5"
						:key="questions.length"
						:setup="setup"
						:questions="questions"
						:busy="busy"
						@save="(a) => act(api.answer, 6, a)"
						@invalid="(m) => (error = m)"
					/>
					<StepDryRun
						v-else-if="cur === 6"
						:setup="setup"
						:busy="busy"
						@rehearse="act(api.dryRun, 6)"
						@mark="(p, v) => act(api.markDryRun, 6, p, v)"
						@next="cur = 7"
					/>
					<StepCheck
						v-else
						:setup="setup"
						:busy="busy"
						@check="act(api.runGate, 7)"
						@create="create"
					/>
				</template>
				<ErrorMessage :message="error" />
			</div>
		</template>
		<template #actions>
			<div class="-mx-6 -mb-1 flex justify-end gap-2 border-t border-outline-gray-1 px-6 pt-4">
				<Button v-if="cur > 1" label="Back" @click="cur--" />
				<Button label="Close" @click="emit('update:modelValue', false)" />
			</div>
		</template>
	</Dialog>
</template>

<script setup>
// New agent: the setup flow in one Dialog. The server owns the setup row and its `step`; every
// call below returns the setup view, and the dialog shows the step the server says (the person
// can step back to an earlier one). Create asks the server, which runs the gate again.
import { ref, watch } from "vue";
import { Button, Dialog, ErrorMessage } from "frappe-ui";
import * as api from "@/api/agentCreation";
import { errMessage } from "@/lib/errors";
import StepReadYou from "./setup/StepReadYou.vue";
import StepDay from "./setup/StepDay.vue";
import StepFlows from "./setup/StepFlows.vue";
import StepMatch from "./setup/StepMatch.vue";
import StepQuestions from "./setup/StepQuestions.vue";
import StepDryRun from "./setup/StepDryRun.vue";
import StepCheck from "./setup/StepCheck.vue";

const props = defineProps({
	modelValue: { type: Boolean, default: false },
	// where the person opened it: "page" (Agents page) or "home" (empty Agents home)
	door: { type: String, default: "page" },
	// a starter job picked on the empty page: the first words of "your day"
	job: { type: String, default: "" },
});
const emit = defineEmits(["update:modelValue", "created"]);

const STEPS = ["Read you", "Your day", "Flows", "Match", "Questions", "Dry run", "Check"];

const setup = ref(null);
const cur = ref(1);
const reached = ref(1); // the furthest step the server has reached
const offers = ref(null);
const questions = ref([]);
const busy = ref(false);
const error = ref("");

function take(res) {
	if (!res || !res.parts) return;
	setup.value = res;
	reached.value = Math.min(Math.max(res.step || 1, reached.value, 1), 7);
}

// One server call: busy while it runs, the server's words on a failure, the new view kept.
async function act(fn, step, ...args) {
	busy.value = true;
	error.value = "";
	try {
		take(await fn(setup.value.name, ...args));
		cur.value = step;
		return true;
	} catch (e) {
		error.value = errMessage(e);
		return false;
	} finally {
		busy.value = false;
	}
}

async function open() {
	setup.value = null;
	offers.value = null;
	questions.value = [];
	error.value = "";
	reached.value = 1;
	try {
		take(await api.start(props.door));
		if (props.job && !setup.value.day_text) setup.value.day_text = props.job;
		cur.value = Math.min(Math.max(setup.value.step || 1, 1), 7);
	} catch (e) {
		error.value = errMessage(e);
	}
}

watch(
	() => props.modelValue,
	(on) => on && open(),
	{ immediate: true }
);

// step 4 and 5 read their own data when they are shown
watch(cur, async (step) => {
	if (!setup.value) return;
	try {
		if (step === 4 && !offers.value) {
			const res = await api.match(setup.value.name);
			offers.value = res.offers || { agents: [], templates: [] };
		} else if (step === 5) {
			questions.value = (await api.templateQuestions(setup.value.name)) || [];
		}
	} catch (e) {
		error.value = errMessage(e);
	}
});

async function onParts(parts) {
	if (await act(api.setParts, 3, parts)) offers.value = null;
}

// Each included part is saved in turn; then the match step opens.
async function onFlows(list) {
	busy.value = true;
	error.value = "";
	try {
		for (const f of list) take(await api.setFlow(setup.value.name, f.work_part, f.transitions));
		offers.value = null;
		cur.value = 4;
	} catch (e) {
		error.value = errMessage(e);
	} finally {
		busy.value = false;
	}
}

async function create() {
	busy.value = true;
	error.value = "";
	try {
		const res = await api.create(setup.value.name);
		if (res.created) {
			emit("created", res.agent);
			emit("update:modelValue", false);
		} else {
			take(res.setup);
			error.value = "The check did not pass. Fix what is marked Blocks.";
			if (setup.value) setup.value.gate = res.gate;
		}
	} catch (e) {
		error.value = errMessage(e);
	} finally {
		busy.value = false;
	}
}
</script>
