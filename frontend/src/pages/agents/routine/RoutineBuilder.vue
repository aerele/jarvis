<template>
	<div class="flex h-full flex-col overflow-hidden">
		<header class="flex h-14 shrink-0 items-center gap-2 border-b px-4">
			<Button
				variant="ghost"
				icon="arrow-left"
				:label="`Back to ${agentName}`"
				@click="back"
			/>
			<AgentAvatar v-if="agentRow" :avatar="agentRow.avatar" size="sm" />
			<span class="shrink-0 text-base text-ink-gray-7">{{ agentName }}</span>
			<span class="text-ink-gray-5">/</span>
			<TextInput
				v-model="title"
				class="min-w-0 max-w-72 flex-1 font-semibold [&_input]:bg-transparent"
				variant="ghost"
				aria-label="Routine name"
				data-title
				maxlength="140"
				:disabled="!data || busy"
			/>
			<Badge
				v-if="proposed"
				data-not-saved
				variant="subtle"
				theme="orange"
				label="Not saved"
			/>
			<TabButtons v-if="data && !proposed" v-model="tab" :buttons="TABS" />
			<span class="flex-1" />
			<span v-if="note" class="hidden text-sm text-ink-gray-6 lg:block" data-note>{{
				note
			}}</span>
			<template v-if="data">
				<span class="text-sm text-ink-gray-7">{{
					data.routine.enabled ? "On" : "Off"
				}}</span>
				<Switch
					data-enabled
					aria-label="Routine on"
					:modelValue="
						data.routine.practice
							? !!data.routine.practice.included
							: !!data.routine.enabled
					"
					:disabled="dirty || !!working || !steps.length"
					@update:modelValue="toggle"
				/>
				<Button
					iconLeft="play"
					:label="tries ? 'Try it' : 'Run now'"
					data-try
					:disabled="dirty || !!working || busy || !steps.length"
					@click="tryIt"
				/>
				<Button
					variant="solid"
					label="Save"
					data-save
					:disabled="!dirty || !ready || busy"
					:loading="working === 'save'"
					@click="save"
				/>
			</template>
		</header>

		<div v-if="error" class="flex flex-1 flex-col items-center justify-center gap-3">
			<p class="text-p-base text-ink-red-4">{{ error }}</p>
			<Button label="Try again" @click="load" />
		</div>
		<div v-else-if="loading" class="flex flex-1 items-center justify-center">
			<JvSpinner />
		</div>
		<div v-else-if="tab === 'runs'" class="flex-1 overflow-y-auto">
			<RoutineRuns :routine="data.routine.name" :tick="runsTick" @open="openRun" />
		</div>
		<div v-else class="flex min-h-0 flex-1 flex-col lg:flex-row">
			<main class="canvas min-h-0 min-w-0 flex-1 overflow-y-auto bg-surface-gray-1">
				<div
					v-if="busy"
					class="mx-auto mt-4 flex w-fit items-center gap-3 rounded-lg border bg-surface-white px-4 py-2 text-base text-ink-gray-8"
					data-busy
				>
					A run is going, or waits for you. You can change the steps after it.
					<Button label="See runs" @click="tab = 'runs'" />
				</div>
				<FlowView
					:steps="steps"
					:start="start"
					:lists="lists"
					:askFirst="askFirst"
					:telegramToo="askOnTelegram && place.state === 'ready'"
					:selected="selected"
					:picking="picking"
					:problems="problems"
					:busy="busy"
					@start="openStart"
					@add="addAt"
					@select="select"
				/>
			</main>
			<aside
				v-if="showPanel"
				class="max-h-[60%] w-full shrink-0 overflow-y-auto border-t lg:max-h-none lg:w-[38.2%] lg:min-w-[440px] lg:border-l lg:border-t-0"
				data-panel
			>
				<div v-if="!data" class="flex flex-col gap-4 p-6" data-new>
					<div>
						<h2 class="text-lg font-semibold text-ink-gray-9">What starts it?</h2>
						<p class="mt-1 text-p-sm text-ink-gray-6">
							Pick one, then add the steps. You can change it later.
						</p>
					</div>
					<div class="divide-y rounded-lg border">
						<button
							v-for="k in STARTS"
							:key="k.kind"
							type="button"
							class="flex w-full items-center gap-3 px-4 py-3 text-left hover:bg-surface-gray-1"
							:data-kind="k.kind"
							:disabled="!!working"
							@click="begin(k.kind)"
						>
							<FeatherIcon
								:name="startType(k.kind).icon"
								class="size-5 shrink-0 text-ink-gray-7"
							/>
							<span class="min-w-0 flex-1">
								<span class="block text-base text-ink-gray-9">{{
									startType(k.kind).label
								}}</span>
								<span class="mt-1 block text-sm text-ink-gray-6">{{
									k.example
								}}</span>
							</span>
							<FeatherIcon
								name="chevron-right"
								class="size-4 shrink-0 text-ink-gray-5"
							/>
						</button>
					</div>
				</div>
				<StepPicker
					v-else-if="picking >= 0"
					:key="picking"
					:steps="steps"
					:index="picking"
					:known="known"
					@pick="add"
					@close="picking = -1"
				/>
				<div v-else-if="selected === 'ask'" class="flex flex-col gap-4 p-6" data-ask-panel>
					<div class="flex items-start gap-2">
						<h2 class="flex-1 text-lg font-semibold text-ink-gray-9">
							Asks you first
						</h2>
						<Button variant="ghost" icon="x" label="Close" @click="selected = ''" />
					</div>
					<div class="flex items-center justify-between gap-4">
						<div>
							<div class="text-base text-ink-gray-8">
								Ask me before it changes anything
							</div>
							<div class="mt-1 text-p-sm text-ink-gray-6">
								{{ locked ? lockedLine : "You see every change and approve it." }}
							</div>
						</div>
						<Switch
							data-ask-first
							:modelValue="askFirst || locked"
							:disabled="locked || busy"
							@update:modelValue="(v) => (askFirst = v)"
						/>
					</div>
					<p v-if="!asking" class="text-p-sm text-ink-gray-6" data-ask-off>
						{{
							works
								? "Its own steps make changes without asking. Changes an agent makes still ask you."
								: "It makes its changes without asking."
						}}
					</p>
					<template v-if="asking || works">
						<div class="flex flex-col gap-2" data-places>
							<h3 class="text-sm text-ink-gray-7">Where to ask me</h3>
							<p
								v-if="place.state === 'not_linked'"
								class="text-p-sm text-ink-gray-7"
								data-link-hint
							>
								You see the question only when you open Jarvis. Link one more app
								to answer from your phone.
							</p>
							<div
								class="divide-y divide-outline-gray-1 rounded-xl bg-surface-gray-1"
							>
								<div class="flex items-center gap-3 px-4 py-3" data-place="jarvis">
									<FeatherIcon
										name="bell"
										class="size-4 shrink-0 text-ink-gray-7"
									/>
									<div class="min-w-0 flex-1">
										<div class="text-base text-ink-gray-9">Jarvis</div>
										<div class="text-p-sm text-ink-gray-7">
											The Approval Board and this agent's chat
										</div>
									</div>
									<Badge variant="subtle" theme="gray" label="Always on" />
								</div>
								<AgentTelegramSection
									v-if="place.state === 'not_linked' && agentRow"
									plain
									:agent="agentRow"
									data-place="telegram"
									@updated="linked"
								/>
								<div
									v-else-if="place.state !== 'off'"
									class="flex items-center gap-3 px-4 py-3"
									data-place="telegram"
								>
									<FeatherIcon
										name="send"
										class="size-4 shrink-0 text-ink-gray-7"
									/>
									<div class="min-w-0 flex-1">
										<div class="text-base text-ink-gray-9">Telegram</div>
										<div class="truncate text-p-sm text-ink-gray-7">
											{{ telegramLine }}
										</div>
									</div>
									<Switch
										v-if="place.state === 'ready'"
										data-ask-telegram
										aria-label="Ask on Telegram"
										:modelValue="askOnTelegram"
										:disabled="busy"
										@update:modelValue="(v) => (askOnTelegram = v)"
									/>
									<Button
										v-else-if="agentRow?.is_owner"
										:data-telegram-fix="place.state"
										:label="place.state === 'no_bot' ? 'Set up' : 'Turn on'"
										@click="settingsOpen = true"
									/>
								</div>
								<div
									v-for="p in LATER"
									:key="p.name"
									class="flex items-center gap-3 px-4 py-3"
									:data-place="p.name.toLowerCase()"
								>
									<FeatherIcon
										:name="p.icon"
										class="size-4 shrink-0 text-ink-gray-7"
									/>
									<div class="min-w-0 flex-1">
										<div class="text-base text-ink-gray-9">{{ p.name }}</div>
										<div class="text-p-sm text-ink-gray-7">Not ready yet</div>
									</div>
									<Badge variant="subtle" theme="gray" label="Later" />
								</div>
							</div>
						</div>
						<div class="flex flex-col gap-1">
							<h3 class="text-sm text-ink-gray-7">If you do not answer</h3>
							<p class="text-p-sm text-ink-gray-8">
								We remind you after 4 hours. The run ends after 24 hours, or when
								the next run starts. Then nothing changes.
							</p>
						</div>
					</template>
				</div>
				<StepPanel
					v-else-if="current"
					:key="current.key"
					:step="current"
					:index="steps.indexOf(current)"
					:problem="problems[steps.indexOf(current) + 1] || ''"
					:busy="busy"
					@update="update"
					@write="write"
					@remove="remove"
					@close="selected = ''"
					@ready="(ok) => (ready = ok)"
				/>
			</aside>
		</div>

		<RoutineStartDialog
			v-if="data && !proposed"
			v-model="startOpen"
			:routine="data.routine"
			:wanted="wanted"
			@saved="startSaved"
		/>
		<AgentSettingsDialog
			v-if="agentRow"
			v-model="settingsOpen"
			section="telegram"
			:agent="agentRow"
			:thread="false"
			@updated="linked"
		/>
		<RoutineRunDrawer
			v-model="runOpen"
			:run="run"
			@retried="refresh"
			@changed="(r) => (run = { ...run, ...r })"
		/>
	</div>
</template>

<script setup>
// The routine page: make a routine and change every step by hand. Widths (1.618): the
// settings take 1 / 2.618 = 38.2% of the page and the flow the rest, sidebar open or shut.
// The routine is made (empty and off) when its start is picked, so its start screen, its field lists
// and its own address work at once. Steps are saved together; a refused save marks the step.
import { computed, onBeforeUnmount, onMounted, provide, ref, watch } from "vue";
import { onBeforeRouteLeave, useRoute, useRouter } from "vue-router";
import {
	Badge,
	Button,
	FeatherIcon,
	Switch,
	TabButtons,
	TextInput,
	confirmDialog,
	toast,
} from "frappe-ui";
import * as api from "@/api/agentsFramework";
import JvSpinner from "@/components/JvSpinner.vue";
import AgentAvatar from "@/pages/agents/components/AgentAvatar.vue";
import AgentSettingsDialog from "@/pages/agents/components/AgentSettingsDialog.vue";
import AgentTelegramSection from "@/pages/agents/components/AgentTelegramSection.vue";
import RoutineRunDrawer from "@/pages/agents/components/RoutineRunDrawer.vue";
import RoutineStartDialog from "@/pages/agents/components/RoutineStartDialog.vue";
import { errHtml, errMessage } from "@/lib/errors";
import {
	agentWorks,
	alwaysAsks,
	fromServer,
	giveAnswer,
	insertStep,
	isChange,
	needsTry,
	newStep,
	removeStep,
	snapshot,
	startType,
	toServer,
} from "@/lib/routineBuilder";
import { blanks } from "@/lib/routineBlanks";
import FlowView from "./FlowView.vue";
import RoutineRuns from "./RoutineRuns.vue";
import StepPanel from "./StepPanel.vue";
import StepPicker from "./StepPicker.vue";
import { recordFieldStore, reportStore, ROUTINE_FORM } from "./useRoutineForm";

const props = defineProps({
	agent: { type: String, required: true },
	routine: { type: String, required: true },
});
const router = useRouter();
const route = useRoute();
const TABS = [
	{ label: "Steps", value: "steps" },
	{ label: "Runs", value: "runs" },
];
// Places that cannot ask yet, shown so the person sees what is coming.
const LATER = [
	{ name: "Slack", icon: "hash" },
	{ name: "WhatsApp", icon: "message-circle" },
];
const STARTS = [
	{ kind: "schedule", example: "Every weekday at 9:00 AM" },
	{ kind: "document_event", example: "A Payment Entry is submitted" },
	{ kind: "state_reached", example: "A Sales Invoice becomes Overdue" },
	{ kind: "app_event", example: "A new mail in Gmail" },
	{ kind: "webhook", example: "Your shop sends an order" },
	{ kind: "manual", example: "Only by hand" },
];

const loading = ref(true);
const error = ref("");
const working = ref("");
const data = ref(null); // EditorDTO; null while the routine is not made yet
const agentRow = ref(null);
const lists = ref(null);
const startData = ref(null); // StartDTO
const steps = ref([]);
const title = ref("New routine");
const askFirst = ref(false);
const askOnTelegram = ref(false);
const settingsOpen = ref(false);
const baseline = ref("");
// A proposal's snapshot as it opened: leaving asks only when the person changed it.
const opened = ref("");
const problems = ref({});
const ready = ref(true);
const selected = ref("");
const picking = ref(-1);
const tab = ref("steps");
const startOpen = ref(false);
const runOpen = ref(false);
const run = ref(null);
const runsTick = ref(0);

const agentName = computed(() => agentRow.value?.agent_name || "Agent");
// A routine the agent proposed in chat (?proposal=<id>): filled in, not made until Save.
const proposal = computed(() =>
	props.routine === "new" ? String(route.query.proposal || "") : ""
);
const proposed = computed(() => !!data.value && !data.value.routine.name);
const busy = computed(() => !!data.value?.busy);
const known = computed(() => (lists.value?.steps || []).map((s) => s.step));
const locked = computed(() => alwaysAsks(steps.value));
const works = computed(() => agentWorks(steps.value));
const lockedLine = computed(() =>
	steps.value.some(isChange)
		? "Always on. Emails and changes in an app ask first."
		: "Always on. Every change the agent makes asks first."
);
const asking = computed(() => askFirst.value || locked.value);
const place = computed(() => data.value?.routine.telegram_place || { state: "off", bot: "" });
const telegramLine = computed(
	() =>
		({
			ready: `Your chat with @${place.value.bot}`,
			no_bot: "This agent has no bot yet",
			changes_off: "This agent cannot ask there yet",
		}[place.value.state] || "")
);
const current = computed(() => steps.value.find((s) => s.key === selected.value));
const tries = computed(() => !!agentRow.value?.draft || needsTry(data.value.routine));
const showPanel = computed(() => !data.value || picking.value >= 0 || !!selected.value);
const dirty = computed(
	() =>
		!!data.value &&
		(!ready.value ||
			snapshot(steps.value, title.value.trim(), askFirst.value, askOnTelegram.value) !==
				baseline.value)
);
// Leaving loses something: a change on a saved routine, or a change made to a proposal (an
// untouched proposal still waits in the chat).
const losesWork = computed(() =>
	proposed.value
		? !ready.value ||
		  snapshot(steps.value, title.value.trim(), askFirst.value, askOnTelegram.value) !==
				opened.value
		: dirty.value
);
const start = computed(() => {
	const d = startData.value;
	const kind = d?.kind || "manual";
	const event = kind === "app_event" ? d.app_event : kind === "webhook" ? d.webhook : null;
	return {
		kind,
		when: kind === "manual" ? "" : d?.when || "",
		fields: event?.fields?.length ? event.fields : [],
	};
});
const note = computed(() => {
	if (!data.value || busy.value) return "";
	if (!ready.value) return "Fill in every condition.";
	if (proposed.value) return "Save it to use it."; // the badge says it is not saved
	if (dirty.value) return "Not saved yet.";
	return "";
});

function pageName() {
	return data.value?.routine.name || (proposal.value ? { proposal: proposal.value } : "");
}
provide(ROUTINE_FORM, {
	steps,
	start,
	lists,
	fieldsOf: recordFieldStore(pageName),
	reports: reportStore(pageName),
});

function show(answer) {
	const keep = steps.value.findIndex((s) => s.key === selected.value);
	data.value = answer;
	steps.value = fromServer(answer.routine.steps);
	title.value = answer.routine.title;
	askFirst.value = !!answer.routine.ask_first;
	askOnTelegram.value = !!answer.routine.ask_on_telegram;
	baseline.value = snapshot(steps.value, title.value, askFirst.value, askOnTelegram.value);
	problems.value = {};
	ready.value = true;
	if (selected.value !== "ask") selected.value = steps.value[keep]?.key || "";
}

async function load() {
	loading.value = true;
	error.value = "";
	try {
		agentRow.value = await api.getAgent(props.agent);
		if (proposal.value && !data.value) await openProposal(proposal.value);
		else if (props.routine !== "new" && data.value?.routine.name !== props.routine)
			await open(props.routine);
		if (data.value && picked) firstPick();
	} catch (e) {
		error.value = errMessage(e);
	} finally {
		loading.value = false;
	}
}
async function open(name) {
	const [answer, found, startDto] = await Promise.all([
		api.getRoutineEditor(name),
		api.getStepLists(name),
		api.getRoutineStart(name),
	]);
	lists.value = found;
	startData.value = startDto;
	show(answer);
}

// The proposal fills the page and stays unsaved (baseline "": Save open, switch and its run button shut).
async function openProposal(id) {
	const found = await api.getRoutineProposal(id);
	if (found.saved_as) {
		await open(found.saved_as); // saved already: its own page, never a second routine
		return goTo(found.saved_as);
	}
	lists.value = found.lists;
	startData.value = found.start;
	show(found.editor);
	opened.value = baseline.value;
	baseline.value = "";
	tab.value = "steps";
}
const goTo = (name) =>
	router.replace({
		name: "RoutineBuilder",
		params: { agent: data.value?.routine.agent || props.agent, routine: name },
	});

// The first pick makes the routine and goes to its own address, where load() opens it. So a read
// that fails is tried again there, and never makes a second routine.
async function begin(kind) {
	working.value = "make";
	try {
		const made = await api.createRoutine(props.agent, title.value.trim());
		picked = kind;
		await router.replace({
			name: "RoutineBuilder",
			params: { agent: props.agent, routine: made.routine.name },
		});
	} catch (e) {
		toast.error(errHtml(e));
	} finally {
		working.value = "";
	}
}
const wanted = ref("");
let picked = "";
// A start with settings opens its screen, else the list of steps opens.
function firstPick() {
	if (picked === "manual") picking.value = 0;
	else {
		wanted.value = picked;
		startOpen.value = true;
	}
	picked = "";
}

function openStart() {
	if (!data.value) return;
	if (dirty.value) return toast.warning("Save the steps first, then change how it starts.");
	startOpen.value = true;
}
async function startSaved() {
	try {
		startData.value = await api.getRoutineStart(data.value.routine.name);
		await refresh();
		// a web address shows its secret once, so that window stays open
		if (start.value.kind !== "webhook") startOpen.value = false;
	} catch (e) {
		toast.error(errHtml(e));
	}
}
watch(startOpen, (isOpen) => {
	if (isOpen) return;
	wanted.value = "";
	if (data.value && !steps.value.length) picking.value = 0;
});

function select(key) {
	selected.value = key;
	picking.value = -1;
}
function addAt(index) {
	if (!data.value) return begin("manual");
	selected.value = "";
	picking.value = index;
}
function add(type) {
	const step = newStep(type, steps.value, picking.value, start.value.kind);
	// the first change turns "Asks you first" on; the person may turn it off in its block
	if (isChange(step) && !steps.value.some(isChange)) askFirst.value = true;
	steps.value = insertStep(steps.value, picking.value, step);
	problems.value = {};
	picking.value = -1;
	selected.value = step.key;
}
function update(step) {
	const i = steps.value.findIndex((s) => s.key === step.key);
	steps.value = steps.value.map((s) => (s.key === step.key ? step : s));
	if (problems.value[i + 1]) problems.value = { ...problems.value, [i + 1]: "" };
}
const write = ({ out, name }) => (steps.value = giveAnswer(steps.value, out, name));
function remove() {
	steps.value = removeStep(steps.value, selected.value);
	problems.value = {};
	ready.value = true;
	selected.value = "";
}

function refuse(found) {
	problems.value = found;
	const first = steps.value[Number(Object.keys(found)[0]) - 1];
	if (first) select(first.key);
	toast.error(
		first ? "Not saved. A step needs a change." : `Not saved. ${Object.values(found)[0]}`
	);
}
async function save() {
	const empty = blanks(steps.value, lists.value);
	if (Object.keys(empty).length) return refuse(empty);
	working.value = "save";
	const wasOn = data.value.routine.enabled;
	const made = proposed.value;
	const body = {
		title: title.value.trim(),
		steps: toServer(steps.value),
		ask_first: askFirst.value,
		ask_on_telegram: askOnTelegram.value,
	};
	try {
		const answer = made
			? await api.saveRoutineProposal(proposal.value, body)
			: await api.saveRoutineSteps(data.value.routine.name, {
					seen: data.value.seen,
					...body,
			  });
		if (!answer.saved) {
			return refuse(Object.fromEntries(answer.problems.map((p) => [p.step, p.text])));
		}
		if (answer.start) startData.value = answer.start;
		show(answer);
		// A web address works only once its secret is made, in the start window.
		const needsSecret =
			made && answer.start?.kind === "webhook" && !answer.start.webhook?.has_secret;
		toast.success(
			needsSecret
				? "Saved. It is switched off. Make its secret to use the web address."
				: made || (wasOn && !answer.routine.enabled)
				? tries.value
					? "Saved. It is switched off. Try it, then switch it on."
					: "Saved. It is switched off. Switch it on when it is ready."
				: "Saved."
		);
		// show() first: the page is no longer dirty, so leaving asks nothing
		if (made) await goTo(answer.routine.name);
		if (needsSecret) startOpen.value = true;
	} catch (e) {
		toast.error(errHtml(e));
	} finally {
		working.value = "";
	}
}

// Read the routine again without touching steps the person is changing.
async function refresh() {
	if (!data.value || proposed.value) return;
	try {
		const answer = await api.getRoutineEditor(data.value.routine.name);
		if (dirty.value) {
			const routine = {
				...data.value.routine,
				telegram_place: answer.routine.telegram_place,
			};
			data.value = { ...data.value, routine, busy: answer.busy };
		} else show(answer);
		runsTick.value += 1;
	} catch {
		// a missed read changes nothing on the page
	}
}
// The agent's Telegram changed (linked here, or set up in its settings): read where it can ask again.
async function linked(fresh) {
	if (fresh) agentRow.value = { ...agentRow.value, ...fresh };
	try {
		const answer = proposed.value
			? (await api.getRoutineProposal(proposal.value)).editor
			: await api.getRoutineEditor(data.value.routine.name);
		const routine = { ...data.value.routine, telegram_place: answer.routine.telegram_place };
		data.value = { ...data.value, routine };
	} catch {
		// the next read of the page shows it
	}
}
async function toggle(on) {
	working.value = "switch";
	try {
		const res = await api.setRoutineEnabled(data.value.routine.name, on);
		if (on && !res.practice && !res.enabled)
			toast.error(res.watch?.text || "Could not switch it on. Try again.");
		else if (res.practice)
			toast.success(
				on ? "It starts when the agent goes live." : "It will not start at go live."
			);
		else toast.success(on ? "Switched on." : "Switched off.");
		await refresh();
	} catch (e) {
		toast.error(errHtml(e));
	} finally {
		working.value = "";
	}
}
async function tryIt() {
	working.value = "try";
	try {
		run.value = await (tries.value ? api.tryRoutine : api.runRoutineNow)(
			data.value.routine.name
		);
		runOpen.value = true;
	} catch (e) {
		toast.error(errHtml(e));
	} finally {
		working.value = "";
	}
	refresh();
}
function openRun(r) {
	run.value = r;
	runOpen.value = true;
}
watch(runOpen, (isOpen) => !isOpen && refresh());

const back = () => router.push({ name: "AgentsList", query: { agent: props.agent } });
onBeforeRouteLeave((to, from, next) => {
	if (!losesWork.value) return next();
	let decided = false;
	confirmDialog({
		title: "Leave without saving?",
		message: "Your changes to this routine will be lost.",
		onConfirm: ({ hideDialog }) => {
			decided = true;
			hideDialog();
			next();
		},
		onCancel: () => {
			if (!decided) next(false);
			decided = true;
		},
	});
});
const guard = (e) => losesWork.value && e.preventDefault();
onMounted(() => {
	window.addEventListener("beforeunload", guard);
	load();
});
onBeforeUnmount(() => window.removeEventListener("beforeunload", guard));
watch(() => props.routine, load);
watch(proposal, (id) => {
	if (!id) return;
	data.value = null;
	load();
});
</script>
