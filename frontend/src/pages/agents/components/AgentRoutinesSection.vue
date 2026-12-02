<template>
	<section class="flex flex-col gap-2" data-section="routines">
		<div class="flex items-center justify-between gap-2 px-1">
			<h3 class="text-sm text-ink-gray-5">Routines</h3>
			<Button
				v-if="thread"
				variant="ghost"
				iconLeft="plus"
				label="New routine"
				@click="emit('ask', 'Help me add a routine to this agent.')"
			/>
		</div>

		<div v-if="!loaded" class="px-1 text-sm text-ink-gray-5">Loading…</div>
		<div v-else-if="error" class="flex items-center gap-3 px-1 text-sm text-ink-red-4">
			{{ error }}
			<Button label="Try again" @click="load" />
		</div>
		<p v-else-if="!routines.length" class="px-1 text-p-sm text-ink-gray-5">No routines yet.</p>

		<div v-else class="divide-y divide-outline-gray-1 rounded-xl bg-surface-gray-1">
			<div v-for="r in routines" :key="r.name" class="flex items-center gap-3 px-4 py-3">
				<FeatherIcon name="clock" class="size-4 shrink-0 text-ink-gray-5" />
				<div class="min-w-0 flex-1">
					<div class="truncate text-base text-ink-gray-9">
						{{ r.title }}
					</div>
					<div class="truncate text-p-sm text-ink-gray-5">{{ statusLine(r) }}</div>
				</div>
				<Button
					v-if="r.is_template"
					label="Copy to my routines"
					:loading="busy === r.name + ':copy'"
					@click="copy(r)"
				/>
				<Switch
					v-if="r.is_owner"
					:modelValue="!!r.enabled"
					:disabled="busy === r.name"
					@update:modelValue="(v) => toggle(r, v)"
				/>
				<!-- Run now and Delete live in a small menu so the row stays calm. -->
				<Dropdown v-if="r.is_owner" placement="right" :options="menu(r)">
					<Button
						variant="ghost"
						icon="more-horizontal"
						label="More"
						:loading="busy === r.name + ':run'"
					/>
				</Dropdown>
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
// Routines section of the Activity column: each own routine with a clock, its title, a muted
// line (Paused, or when it runs), its Switch and a small menu with Run now and Delete (asks first). A template (the owner's routine) only offers Copy
// to my routines. A run opens in RoutineRunDrawer. New routine hands a sentence to the
// composer of this agent's thread ("ask"); it never sends it.
import { onMounted, ref, watch } from "vue";
import { Button, Dropdown, FeatherIcon, Switch, toast } from "frappe-ui";
import * as api from "@/api/agentsFramework";
import { setIfChanged } from "@/lib/sameData";
import { errHtml, errMessage } from "@/lib/errors";
import { routineWhen } from "@/lib/agentRoutineWhen";
import AgentConfirmDialog from "./AgentConfirmDialog.vue";
import RoutineRunDrawer from "./RoutineRunDrawer.vue";

const props = defineProps({
	agent: { type: Object, required: true },
	// false where no chat is open (the /agents fallback): there is no composer to fill
	thread: { type: Boolean, default: true },
	// bumped by the panel to read the routines again (a save from the chat, focus, a timer)
	tick: { type: Number, default: 0 },
});
const emit = defineEmits(["ask"]);

const routines = ref([]);
// the first read only: a background read never shows "Loading…" or blanks the list
const loaded = ref(false);
const error = ref("");
const busy = ref("");
const drawerOpen = ref(false);
const drawerRun = ref(null);
const deleting = ref(null);

async function load() {
	try {
		setIfChanged(routines, (await api.listRoutines(props.agent.name)) || []);
		error.value = "";
	} catch (e) {
		error.value = errMessage(e);
	} finally {
		loaded.value = true;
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

// The muted line under the title: Paused, or when it runs. A template is the owner's routine:
// it says when it runs, since the switch is not the viewer's. A routine switched off for a
// step that is not clear says so (Amendments 35); one that asks before its changes says that too.
function statusLine(r) {
	if (r.needs_fix && !r.enabled) return "Needs a clearer step";
	const when = r.enabled || r.is_template ? routineWhen(r) : "Paused";
	return r.ask_first ? `${when}. Asks you before changes` : when;
}

function menu(r) {
	return [
		{ label: "Run now", icon: "play", onClick: () => runNow(r) },
		{ label: "Delete", icon: "trash-2", theme: "red", onClick: () => (deleting.value = r) },
	];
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
watch(() => props.tick, load);
</script>
