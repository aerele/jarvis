<template>
	<div class="flex flex-col gap-4" data-view-settings>
		<div v-if="error" class="flex items-center gap-3 text-sm text-ink-red-4">
			{{ error }}
			<Button label="Try again" @click="load" />
		</div>
		<template v-else>
			<p class="px-1 text-p-sm text-ink-gray-7">
				Numbers and words its routines read each time they run. Change one here and every
				routine of this agent uses it from the next run.
			</p>
			<div
				v-for="s in settings"
				:key="s.key"
				class="flex flex-col gap-1"
				:data-setting="s.key"
			>
				<Switch
					v-if="s.type === 'yesno'"
					:label="s.label"
					:modelValue="Boolean(draft[s.key])"
					@update:modelValue="(v) => (draft[s.key] = v)"
				/>
				<FormControl
					v-else
					:label="s.label"
					:type="controlType(s)"
					:options="s.type === 'choice' ? choiceOptions(s) : undefined"
					:disabled="loading"
					:modelValue="draft[s.key]"
					@update:modelValue="(v) => (draft[s.key] = v)"
				/>
				<span v-if="isChanged(s)" class="px-1 text-p-sm text-ink-gray-6">
					Standard answer: {{ shown(s.default) }}
				</span>
			</div>
			<div class="flex justify-end gap-2">
				<Button
					variant="solid"
					label="Save"
					:loading="busy"
					:disabled="!dirty"
					@click="save"
				/>
			</div>
		</template>
	</div>
</template>

<script setup>
// The owner's Settings tab: the typed settings an agent was made with (a number, a word, a
// choice, yes or no, a record). Own Save, own endpoint (api_settings, owner only). The count goes
// up so the tab can hide itself while the agent has none.
import { computed, onMounted, ref, watch } from "vue";
import { Button, FormControl, Switch, toast } from "frappe-ui";
import * as api from "@/api/agentsFramework";
import { errHtml, errMessage } from "@/lib/errors";

const props = defineProps({ agent: { type: Object, required: true } });
const emit = defineEmits(["count"]);

const settings = ref([]);
const draft = ref({});
const loading = ref(false);
const busy = ref(false);
const error = ref("");

const current = (s) => (s.value !== null && s.value !== undefined ? s.value : s.default);
const controlType = (s) =>
	s.type === "number" ? "number" : s.type === "choice" ? "select" : "text";
const choiceOptions = (s) => (s.choices || []).map((c) => ({ label: c, value: c }));
const shown = (v) =>
	typeof v === "boolean"
		? v
			? "yes"
			: "no"
		: v === null || v === undefined
		? "none"
		: String(v);
const isChanged = (s) =>
	s.default !== null && s.default !== undefined && draft.value[s.key] !== s.default;

const dirty = computed(() => settings.value.some((s) => draft.value[s.key] !== current(s)));

function apply(rows) {
	settings.value = rows || [];
	draft.value = Object.fromEntries(settings.value.map((s) => [s.key, current(s)]));
	emit("count", settings.value.length);
}

async function load() {
	loading.value = true;
	error.value = "";
	try {
		apply(await api.getAgentSettings(props.agent.name));
	} catch (e) {
		error.value = errMessage(e);
	} finally {
		loading.value = false;
	}
}

async function save() {
	busy.value = true;
	const values = {};
	for (const s of settings.value) {
		if (draft.value[s.key] === current(s)) continue;
		const v = draft.value[s.key];
		values[s.key] = s.type === "number" && v !== "" && v !== null ? Number(v) : v;
	}
	try {
		apply(await api.setAgentSettings(props.agent.name, values));
		toast.success("Saved.");
	} catch (e) {
		toast.error(errHtml(e));
	} finally {
		busy.value = false;
	}
}

onMounted(load);
watch(() => props.agent.name, load);
</script>
