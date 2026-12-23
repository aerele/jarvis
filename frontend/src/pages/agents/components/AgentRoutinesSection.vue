<template>
	<section class="flex flex-col gap-2" data-section="routines">
		<div class="flex items-center justify-between gap-2 px-1">
			<h3 class="text-sm text-ink-gray-7">Routines</h3>
			<Dropdown v-if="thread" placement="right" :options="NEW">
				<Button variant="ghost" iconLeft="plus" label="New routine" data-new-routine />
			</Dropdown>
			<Button
				v-else
				variant="ghost"
				iconLeft="plus"
				label="New routine"
				data-new-routine
				@click="openPage('new')"
			/>
		</div>

		<div v-if="!loaded" class="px-1 text-sm text-ink-gray-7">Loading…</div>
		<div v-else-if="error" class="flex items-center gap-3 px-1 text-sm text-ink-red-4">
			{{ error }}
			<Button label="Try again" @click="load" />
		</div>
		<div
			v-else-if="offerFirst"
			data-first-routine
			class="flex items-start gap-3 rounded-xl bg-surface-gray-1 px-4 py-3"
		>
			<FeatherIcon name="clock" class="mt-0.5 size-4 shrink-0 text-ink-gray-6" />
			<div class="min-w-0 flex-1">
				<div class="text-base text-ink-gray-9">Set up its first routine</div>
				<div class="text-p-sm text-ink-gray-7">
					Your agent does work on its own with a routine.
				</div>
				<div class="mt-2 flex flex-wrap items-center gap-2">
					<Button
						data-start-in-chat
						variant="solid"
						label="Start in chat"
						:loading="offering"
						@click="startInChat"
					/>
					<Button data-offer-not-now variant="ghost" label="Not now" @click="notNow" />
				</div>
			</div>
		</div>
		<div
			v-else-if="!routines.length"
			data-routines-empty
			class="flex items-center gap-3 rounded-xl bg-surface-gray-1 px-4 py-3"
		>
			<FeatherIcon name="clock" class="size-4 shrink-0 text-ink-gray-6" />
			<div class="min-w-0 flex-1">
				<template v-if="agent.draft">
					<div class="text-base text-ink-gray-9">No routines</div>
					<div class="text-p-sm text-ink-gray-6">It helps in chat only</div>
				</template>
				<template v-else>
					<div class="text-base text-ink-gray-9">No routines yet</div>
					<div class="text-p-sm text-ink-gray-6">Run a task on a schedule</div>
				</template>
			</div>
		</div>

		<div
			v-if="loaded && !error && waiting.length"
			data-practice-need
			class="flex items-center gap-3 rounded-xl bg-surface-gray-1 px-4 py-3"
		>
			<FeatherIcon name="play-circle" class="size-4 shrink-0 text-ink-gray-6" />
			<div class="min-w-0 flex-1">
				<div class="text-base text-ink-gray-9">
					{{
						waiting.length === 1
							? "1 new routine needs"
							: `${waiting.length} new routines need`
					}}
					a practice run
				</div>
				<div class="text-p-sm text-ink-gray-7">
					Run practice to switch {{ waiting.length === 1 ? "it" : "them" }} on.
				</div>
			</div>
			<Button
				data-run-practice
				variant="solid"
				label="Run practice"
				@click="practiceOpen = true"
			/>
		</div>

		<div
			v-if="loaded && !error && routines.length"
			class="divide-y divide-outline-gray-1 rounded-xl bg-surface-gray-1"
		>
			<div v-for="r in shown" :key="r.name" class="flex items-center gap-3 px-4 py-3">
				<FeatherIcon
					v-if="failed(r)"
					name="x-circle"
					aria-label="Last run failed"
					class="size-4 shrink-0 text-ink-red-4"
				/>
				<FeatherIcon v-else name="clock" class="size-4 shrink-0 text-ink-gray-6" />
				<div class="min-w-0 flex-1">
					<div class="flex items-center gap-2">
						<span class="truncate text-base text-ink-gray-9">{{ r.title }}</span>
						<Badge
							v-if="waitsLive(r)"
							data-needs-practice
							variant="subtle"
							theme="gray"
							label="Needs practice"
						/>
					</div>
					<div
						class="truncate text-p-sm"
						:class="failed(r) ? 'text-ink-red-4' : 'text-ink-gray-7'"
					>
						{{ failed(r) ? failedLine(r) : statusLine(r) }}
					</div>
				</div>
				<Button
					v-if="r.is_template"
					label="Copy to my routines"
					:loading="busy === r.name + ':copy'"
					@click="copy(r)"
				/>
				<Switch
					v-if="r.is_owner"
					:modelValue="r.practice ? !!r.practice.included : !!r.enabled"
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
			<!-- The card's footer rows: the rest of the routines, in place, and View runs. -->
			<Button
				v-if="sorted.length > SHOWN"
				variant="ghost"
				data-view-all
				:class="FOOTER"
				:label="expanded ? 'Show less' : `View all ${sorted.length} routines`"
				:iconRight="expanded ? 'chevron-up' : 'chevron-down'"
				@click="expanded = !expanded"
			/>
			<button
				v-if="hasRuns"
				type="button"
				data-view-runs
				class="flex w-full items-center gap-3 px-4 py-3 text-left"
				@click="emit('view-runs')"
			>
				<span class="min-w-0 flex-1">
					<span class="block text-base text-ink-gray-9">View runs</span>
					<span
						v-if="lastRun"
						data-last-run
						class="block truncate text-p-sm text-ink-gray-7"
						>{{ lastRun }}</span
					>
				</span>
				<FeatherIcon name="chevron-right" class="size-3.5 shrink-0 text-ink-gray-4" />
			</button>
		</div>

		<AgentConfirmDialog
			:modelValue="!!deleting"
			:title="deleting ? `Delete ${deleting.title}?` : ''"
			message="Deletes the routine and its run history. This can't be undone."
			@update:modelValue="(v) => !v && (deleting = null)"
			@confirm="confirmDelete"
		/>
		<Dialog
			v-model="practiceOpen"
			:options="{ title: 'Practise the new routines', size: '3xl' }"
		>
			<template #body-content>
				<div class="h-[70vh] overflow-hidden rounded-lg border">
					<AgentPractice
						:agent="agent"
						@chat-open="onPracticed"
						@change-rules="leavePractice('change-rules')"
						@open-settings="leavePractice('open-settings')"
					/>
				</div>
			</template>
		</Dialog>
		<RoutineStartDialog v-model="startOpen" :routine="starting" @saved="load" />
		<RoutineStepsDialog v-model="stepsOpen" :routine="stepsOf" />
		<RoutineRunDrawer
			v-model="drawerOpen"
			:run="drawerRun"
			@retried="load"
			@changed="changed"
		/>
	</section>
</template>

<script setup>
// Routines section of the Activity view: two rows by default (the soonest next run first, paused
// last), "View all N routines" opens the rest in place and "Show less" folds them, "View runs"
// asks the panel for the Runs view. The row order is set when the agent's routines first load and stays put after that. A row is a clock, its title, a muted line (Off, or when
// it runs), its Switch and a small menu with Run now, Try it, How it starts and What it does (each a Dialog), Always ask first (only when the routine acts on its own on outside text) and Delete (asks first). When the last run
// failed the clock is a red x and the line says so. A template (the owner's routine) only offers Copy
// to my routines. A run opens in RoutineRunDrawer. New routine hands a sentence to the
// composer of this agent's thread ("ask"); it never sends it.
import { computed, onMounted, ref, watch } from "vue";
import { useRouter } from "vue-router";
import { Badge, Button, Dialog, Dropdown, FeatherIcon, Switch, toast } from "frappe-ui";
import * as api from "@/api/agentsFramework";
import { setIfChanged } from "@/lib/sameData";
import { routineOfferChanged } from "@/lib/routineOffer";
import { errHtml, errMessage } from "@/lib/errors";
import { routineWhen } from "@/lib/agentRoutineWhen";
import { formatDate, formatLocalMs, timeAgo } from "@/utils/datetime";
import AgentConfirmDialog from "./AgentConfirmDialog.vue";
import AgentPractice from "./AgentPractice.vue";
import RoutineRunDrawer from "./RoutineRunDrawer.vue";
import RoutineStartDialog from "./RoutineStartDialog.vue";
import RoutineStepsDialog from "./RoutineStepsDialog.vue";

const props = defineProps({
	agent: { type: Object, required: true },
	// false where no chat is open (the /agents fallback): there is no composer to fill
	thread: { type: Boolean, default: true },
	// bumped by the panel to read the routines again (a save from the chat, focus, a timer)
	tick: { type: Number, default: 0 },
	// the agent has at least one run: View runs only shows then
	hasRuns: { type: Boolean, default: false },
	// "Last run 9:00 am, done": the line under View runs
	lastRun: { type: String, default: "" },
});
const emit = defineEmits([
	"ask",
	"send",
	"view-runs",
	"practiced",
	"change-rules",
	"open-settings",
]);

const router = useRouter();
const openPage = (routine) =>
	router.push({ name: "RoutineBuilder", params: { agent: props.agent.name, routine } });
const NEW = [
	{ label: "Build it step by step", icon: "list", onClick: () => openPage("new") },
	{
		label: "Tell Jarvis in the chat",
		icon: "message-circle",
		onClick: () => emit("ask", "Help me add a routine to this agent."),
	},
];

// Two rows by default, the soonest next run first, paused ones last.
const SHOWN = 2;
// a full-width footer row of the card, the label left and the chevron right
const FOOTER = "!h-auto !w-full !justify-between !rounded-none !px-4 !py-3 !text-base";
const expanded = ref(false);

const routines = ref([]);
// the first read only: a background read never shows "Loading…" or blanks the list
const loaded = ref(false);
const error = ref("");
const busy = ref("");
const drawerOpen = ref(false);
const drawerRun = ref(null);
const deleting = ref(null);
const startOpen = ref(false);
const starting = ref(null);
const stepsOpen = ref(false);
const stepsOf = ref(null);

// A routine of a live agent that waits for its practice run (the server says so in `practice`).
const waitsLive = (r) => !!r.practice && !props.agent.draft;
const waiting = computed(() => routines.value.filter((r) => r.is_owner && waitsLive(r)));
const practiceOpen = ref(false);
// The practice dialog closes first, then the host opens the rules or the settings: one dialog at a time.
function leavePractice(what) {
	practiceOpen.value = false;
	emit(what);
}
// The practice passed: its routines are on now. Read them and the agent again.
function onPracticed() {
	if (practiceOpen.value) {
		practiceOpen.value = false;
		toast.success("Practice passed. Its routines are on.");
	}
	load();
	emit("practiced");
}

const paused = (r) => !r.enabled && !r.is_template;
// The time of the next run as a sortable number; a routine with no next run (manual, an event) sorts after the timed ones.
const nextAt = (r) =>
	r.next_run_at ? Date.parse(String(r.next_run_at).replace(" ", "T")) : Infinity;
const rank = (list) =>
	list
		.map((r, i) => ({ r, i }))
		.sort((a, b) => paused(a.r) - paused(b.r) || nextAt(a.r) - nextAt(b.r) || a.i - b.i)
		.map((x) => x.r.name);
// The order is worked out once, when this agent's routines first load, and kept for as long as the
// page stays on that agent: a reload after a switch, a save or a run never moves a row, so a wrong
// click is easy to put right. A routine that is new since then goes at the end.
const order = ref([]);
let orderedFor = null;
const sorted = computed(() => {
	const byName = new Map(routines.value.map((r) => [r.name, r]));
	const known = order.value.filter((n) => byName.has(n));
	const rest = routines.value.map((r) => r.name).filter((n) => !known.includes(n));
	return [...known, ...rest].map((n) => byName.get(n));
});
const shown = computed(() => (expanded.value ? sorted.value : sorted.value.slice(0, SHOWN)));

// The owner's live agent with no routine offers the first one, unless "Not now" was said.
// null: not asked or not answered, so the plain empty card shows.
const offerState = ref(null);
const offering = ref(false);
const canOffer = () => props.thread && !!props.agent.is_owner && !props.agent.draft;
const offerFirst = computed(
	() =>
		!routines.value.length &&
		canOffer() &&
		offerState.value !== null &&
		offerState.value !== "dismissed"
);
async function readOffer() {
	try {
		offerState.value = (await api.getRoutineSuggestions(props.agent.name))?.state || "";
	} catch {
		offerState.value = null;
	}
}
async function startInChat() {
	offering.value = true;
	try {
		const data = await api.describeOwnRoutine(props.agent.name);
		if (data?.message) emit("send", data.message);
		routineOfferChanged.value++;
	} catch (e) {
		toast.error(errHtml(e));
	} finally {
		offering.value = false;
	}
}
async function notNow() {
	try {
		await api.dismissRoutineSuggestions(props.agent.name);
		offerState.value = "dismissed";
		routineOfferChanged.value++;
	} catch (e) {
		toast.error(errHtml(e));
	}
}
watch(routineOfferChanged, () => canOffer() && !routines.value.length && readOffer());

async function load() {
	try {
		const list = (await api.listRoutines(props.agent.name)) || [];
		// before the list lands, so the plain empty card never flashes first
		if (!list.length && canOffer()) await readOffer();
		setIfChanged(routines, list);
		if (orderedFor !== props.agent.name) {
			order.value = rank(routines.value);
			orderedFor = props.agent.name;
		}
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
		// A routine that waits for practice (a draft's, or a live agent's new one) is only put in
		// the practice or left out of it; it runs after that.
		if (res?.practice) {
			toast.success(on ? "It will be in the practice." : "It is left out of the practice.");
			emit("practiced");
			return;
		}
		// A switch-on that the app check refused is not an error: the routine comes back off,
		// with the sentence that says why.
		if (on && !res?.enabled) {
			toast.error(res?.watch?.text || "Could not switch it on. Try again.");
			return;
		}
		toast.success(on ? "Switched on." : "Switched off.");
		if (on && res?.watch?.text) toast.success(res.watch.text);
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

async function tryIt(r) {
	busy.value = r.name + ":run";
	try {
		drawerRun.value = await api.tryRoutine(r.name);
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

// The muted line under the title: Off, or when it runs. A template is the owner's routine:
// it says when it runs, since the switch is not the viewer's. A routine switched off for a
// step that is not clear says so (Amendments 35); one that asks before its changes says that too.
function statusLine(r) {
	if (r.needs_fix && !r.enabled) return "Needs a clearer step";
	// A draft's routines run only once it is live, and only those practised right.
	if (props.agent.draft && r.practice?.included) {
		const starts = r.practice.right
			? "starts when live"
			: "needs a practice run after go live";
		return `${routineWhen(r)} · ${starts}`;
	}
	// A live agent's new routine says what it waits for (the badge on its title), not a plain Off.
	if (waitsLive(r)) return routineWhen(r);
	const when = r.enabled || r.is_template ? routineWhen(r) : "Off";
	const line = r.ask_first ? `${when}. Asks you before changes` : when;
	// The owner allowed changes that follow outside text to run with no question: say so.
	return r.apps_by_itself ? `${line}. Acts on its own` : line;
}

// A routine whose last run failed says so on its row, in red (RunDTO status "failed").
const failed = (r) => !!r.last_run && r.last_run.status === "failed";
function failedLine(r) {
	const at = r.last_run.finished_at || r.last_run.started_at;
	if (!at) return "Last run failed";
	const day = "YYYY-MM-DD";
	const today = formatDate(at, day) === formatLocalMs(Date.now(), day);
	return today ? "Last run failed today" : `Last run failed ${timeAgo(at)}`;
}

function menu(r) {
	return [
		{ label: "Run now", icon: "play", onClick: () => runNow(r) },
		{ label: "Try it", icon: "eye", onClick: () => tryIt(r) },
		{ label: "Edit steps", icon: "edit-2", onClick: () => openPage(r.name) },
		{ label: "How it starts", icon: "zap", onClick: () => openStart(r) },
		{ label: "What it does", icon: "list", onClick: () => openSteps(r) },
		// Only when it acts on its own. Off needs no card: turning it off is always safe.
		...(r.apps_by_itself
			? [{ label: "Always ask first", icon: "shield", onClick: () => askFirstAgain(r) }]
			: []),
		{ label: "Delete", icon: "trash-2", theme: "red", onClick: () => (deleting.value = r) },
	];
}

async function askFirstAgain(r) {
	busy.value = r.name;
	try {
		const res = await api.setRoutineAppsByItselfOff(r.name);
		routines.value = routines.value.map((x) => (x.name === r.name ? res : x));
		toast.success("It will ask you first.");
	} catch (e) {
		toast.error(errHtml(e));
	} finally {
		busy.value = "";
	}
}

function openSteps(r) {
	stepsOf.value = r;
	stepsOpen.value = true;
}

function openStart(r) {
	starting.value = r;
	startOpen.value = true;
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
// Go live flips the agent out of draft: its routines (and their practice marks) are read again.
watch(() => props.agent.draft, load);
</script>
