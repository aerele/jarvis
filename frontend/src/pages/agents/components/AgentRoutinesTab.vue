<template>
	<div class="flex flex-col gap-4 p-5">
		<div>
			<h2 class="text-lg font-medium text-ink-gray-9">Routines</h2>
			<p class="text-p-base text-ink-gray-6">
				Steps the agent runs on a schedule or on demand.
			</p>
		</div>

		<div v-if="loading && !routines.length" class="py-6 text-sm text-ink-gray-5">Loading…</div>
		<div v-else-if="error" class="flex items-center gap-3 text-sm text-ink-red-4">
			{{ error }}
			<Button label="Try again" @click="load" />
		</div>
		<div
			v-else-if="!routines.length"
			class="flex flex-col items-center gap-1 py-10 text-center"
		>
			<FeatherIcon name="repeat" class="size-7.5 text-ink-gray-5" />
			<span class="mt-2 text-lg font-medium text-ink-gray-8">No routines yet</span>
			<span class="text-p-base text-ink-gray-6">Ask the agent in chat to create one.</span>
		</div>

		<div v-else class="divide-y rounded-lg border">
			<div v-for="r in routines" :key="r.name" class="flex flex-col gap-2 px-4 py-3">
				<div class="flex items-center gap-3">
					<Switch
						v-if="r.is_owner"
						:modelValue="!!r.enabled"
						:disabled="busy === r.name"
						@update:modelValue="(v) => toggle(r, v)"
					/>
					<Badge
						v-else-if="!r.is_template"
						variant="subtle"
						:theme="r.enabled ? 'green' : 'gray'"
						:label="r.enabled ? 'On' : 'Paused'"
					/>
					<span class="min-w-0 flex-1 truncate text-base font-medium text-ink-gray-9">
						{{ r.title }}
					</span>
					<Button
						v-if="r.last_run && !r.is_template"
						variant="ghost"
						:data-last-run="r.last_run.name"
						@click="openRun(r.last_run.name)"
					>
						<Badge
							variant="subtle"
							:theme="runStatusTheme(r.last_run.status)"
							:label="runStatusLabel(r.last_run.status)"
						/>
					</Button>
					<Button
						v-if="r.is_template"
						label="Copy to my routines"
						:loading="busy === r.name + ':copy'"
						@click="copy(r)"
					/>
					<Button
						v-if="r.is_owner"
						label="Run now"
						:loading="busy === r.name + ':run'"
						@click="runNow(r)"
					/>
					<Button
						v-if="r.is_owner"
						variant="ghost"
						label="Delete"
						@click="deleting = r"
					/>
				</div>
				<ol
					v-if="r.steps && r.steps.length"
					class="list-inside list-decimal text-sm text-ink-gray-6"
				>
					<li v-for="s in r.steps" :key="s.step_no">{{ s.label || s.step }}</li>
				</ol>
			</div>
		</div>

		<AgentConfirmDialog
			:modelValue="!!deleting"
			:title="deleting ? `Delete ${deleting.title}?` : ''"
			message="Deletes the routine and its run history. This can't be undone."
			@update:modelValue="(v) => !v && (deleting = null)"
			@confirm="confirmDelete"
		/>
		<RoutineRunDrawer
			v-model="drawerOpen"
			:run="drawerRun"
			@retried="load"
			@changed="changed"
		/>
	</div>
</template>

<script setup>
// Routines tab: each own routine with its Switch, last run, Run now and its steps in
// plain words, and Delete (asks first). A template (the owner's routine) only offers Copy
// to my routines. A run opens in RoutineRunDrawer.
import { onMounted, ref, watch } from "vue";
import { Badge, Button, FeatherIcon, Switch, toast } from "frappe-ui";
import * as api from "@/api/agentsFramework";
import { errHtml, errMessage } from "@/lib/errors";
import { runStatusLabel, runStatusTheme } from "@/lib/agentRuns";
import AgentConfirmDialog from "./AgentConfirmDialog.vue";
import RoutineRunDrawer from "./RoutineRunDrawer.vue";

const props = defineProps({ agent: { type: Object, required: true } });

const routines = ref([]);
const loading = ref(false);
const error = ref("");
const busy = ref("");
const drawerOpen = ref(false);
const drawerRun = ref(null);
const deleting = ref(null);

async function load() {
	loading.value = true;
	error.value = "";
	try {
		routines.value = (await api.listRoutines(props.agent.name)) || [];
	} catch (e) {
		error.value = errMessage(e);
	} finally {
		loading.value = false;
	}
}

async function toggle(r, on) {
	busy.value = r.name;
	try {
		const res = await api.setRoutineEnabled(r.name, on);
		routines.value = routines.value.map((x) => (x.name === r.name ? res : x));
	} catch (e) {
		toast.error(errHtml(e));
	} finally {
		busy.value = "";
	}
}

async function copy(r) {
	busy.value = r.name + ":copy";
	try {
		await api.copyRoutine(r.name);
		await load();
	} catch (e) {
		toast.error(errHtml(e));
	} finally {
		busy.value = "";
	}
}

async function runNow(r) {
	busy.value = r.name + ":run";
	try {
		drawerRun.value = await api.runRoutineNow(r.name);
		drawerOpen.value = true;
		await load();
	} catch (e) {
		toast.error(errHtml(e));
	} finally {
		busy.value = "";
	}
}

async function confirmDelete() {
	const r = deleting.value;
	if (!r) return;
	// Close and drop the row first, so no stale row waits on the server.
	deleting.value = null;
	const before = routines.value;
	routines.value = before.filter((x) => x.name !== r.name);
	try {
		await api.deleteRoutine(r.name);
		await load();
	} catch (e) {
		routines.value = before;
		toast.error(errHtml(e));
	}
}

function changed(fresh) {
	drawerRun.value = { ...drawerRun.value, ...fresh };
}

// The list shows the run's final state once the run view closes.
watch(drawerOpen, (open) => {
	if (!open) load();
});

async function openRun(name) {
	try {
		drawerRun.value = await api.getRun(name);
		drawerOpen.value = true;
	} catch (e) {
		toast.error(errHtml(e));
	}
}

onMounted(load);
watch(() => props.agent.name, load);
</script>
