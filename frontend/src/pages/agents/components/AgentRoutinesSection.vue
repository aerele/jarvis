<template>
	<section class="flex flex-col gap-2" data-section="routines">
		<div class="flex items-center justify-between gap-2">
			<h3 class="text-base font-medium text-ink-gray-9">Routines</h3>
			<Button
				v-if="thread"
				variant="subtle"
				iconLeft="plus"
				label="New routine"
				@click="emit('ask', 'Help me add a routine to this agent.')"
			/>
		</div>

		<div v-if="loading && !routines.length" class="text-sm text-ink-gray-5">Loading…</div>
		<div v-else-if="error" class="flex items-center gap-3 text-sm text-ink-red-4">
			{{ error }}
			<Button label="Try again" @click="load" />
		</div>
		<p v-else-if="!routines.length" class="text-p-sm text-ink-gray-5">No routines yet.</p>

		<div v-else class="divide-y rounded-lg border">
			<div v-for="r in routines" :key="r.name" class="flex flex-col gap-2 px-3 py-2.5">
				<div class="flex items-center gap-2">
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
					<div class="min-w-0 flex-1">
						<div class="truncate text-base font-medium text-ink-gray-9">
							{{ r.title }}
						</div>
						<div class="truncate text-p-sm text-ink-gray-5">{{ routineWhen(r) }}</div>
					</div>
				</div>
				<div class="flex items-center gap-2">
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
	</section>
</template>

<script setup>
// Routines section of the Activity column: each own routine with its title, when it runs, its
// Switch, Run now and Delete (asks first). A template (the owner's routine) only offers Copy
// to my routines. A run opens in RoutineRunDrawer. New routine hands a sentence to the
// composer of this agent's thread ("ask"); it never sends it.
import { onMounted, ref, watch } from "vue";
import { Badge, Button, Switch, toast } from "frappe-ui";
import * as api from "@/api/agentsFramework";
import { errHtml, errMessage } from "@/lib/errors";
import { routineWhen } from "@/lib/agentRoutineWhen";
import AgentConfirmDialog from "./AgentConfirmDialog.vue";
import RoutineRunDrawer from "./RoutineRunDrawer.vue";

const props = defineProps({
	agent: { type: Object, required: true },
	// false where no chat is open (the /agents fallback): there is no composer to fill
	thread: { type: Boolean, default: true },
});
const emit = defineEmits(["ask"]);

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

onMounted(load);
watch(() => props.agent.name, load);
</script>
