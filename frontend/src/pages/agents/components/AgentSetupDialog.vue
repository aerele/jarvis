<template>
	<Dialog
		:modelValue="modelValue"
		:options="{
			title: editAgent
				? `Change rules of ${editAgent.agent_name}`
				: addTo
				? `Add to ${addTo.agent_name}`
				: 'New agent',
			size: '4xl',
		}"
		@update:modelValue="onDialog"
	>
		<template #body>
			<!-- One fixed size on every step, shared with Agent settings: 896 px wide (4xl) by
			     704 px (896 / 1.618 = 554 -> 552, one 1.272 step up = 702, on the 8 px grid). -->
			<div class="flex h-[min(704px,calc(100vh-64px))] flex-col" data-shell>
				<div class="flex shrink-0 flex-col gap-3 px-6 pb-4 pt-5" data-head>
					<div class="flex items-center gap-3">
						<AgentAvatar :avatar="look" size="md" :thinking="busy || creating" />
						<div class="min-w-0 flex-1">
							<h2 class="truncate text-lg font-semibold text-ink-gray-9">
								{{ title }}
							</h2>
							<div class="text-p-sm text-ink-gray-7" data-step-name>
								{{ stepName }}
							</div>
						</div>
						<Button
							variant="ghost"
							icon="x"
							aria-label="Close"
							@click="onDialog(false)"
						/>
					</div>
					<div
						class="flex gap-1"
						role="progressbar"
						:aria-valuenow="shownStep"
						aria-valuemin="1"
						:aria-valuemax="shownNames.length"
						data-bars
					>
						<span
							v-for="(n, i) in shownNames"
							:key="n"
							:title="n"
							class="h-[3px] flex-1 rounded-full"
							:class="i + 1 <= shownStep ? 'bg-surface-gray-7' : 'bg-surface-gray-3'"
							:data-bar="i + 1 <= shownStep ? 'on' : 'off'"
						/>
					</div>
				</div>
				<div class="min-h-0 flex-1 overflow-y-auto px-6 pb-6 pt-1" data-body>
					<Transition name="cv-fade" mode="out-in">
						<div
							v-if="phase === 'building'"
							key="build"
							class="flex min-h-[420px] flex-col items-center justify-center gap-4"
							data-building
						>
							<AgentAvatar :avatar="look" size="xl" thinking class="cv-grow" />
							<div class="text-lg font-semibold text-ink-gray-9">{{ title }}</div>
							<div class="flex items-center gap-2 text-p-base text-ink-gray-7">
								<LoadingIndicator class="size-4" />
								{{ addTo ? `Adding to ${addTo.agent_name}` : "Making your agent" }}
							</div>
						</div>
						<div
							v-else
							key="steps"
							class="flex min-h-[320px] flex-col gap-4 transition-opacity duration-150"
							:class="creating ? 'pointer-events-none opacity-50' : ''"
						>
							<StepSkeleton
								v-if="!setup && !error"
								:text="editAgent ? 'Getting ready...' : undefined"
							/>
							<div
								v-else-if="!setup"
								class="flex flex-col items-start gap-3 rounded-xl bg-surface-gray-2 p-4"
								data-load-failed
							>
								<span class="text-p-base text-ink-gray-9"
									>The setup did not load.</span
								>
								<Button
									data-retry
									label="Retry"
									:loading="starting"
									@click="retryOpen"
								/>
							</div>
							<template v-else-if="setup">
								<div
									v-if="unfinished"
									class="flex flex-wrap items-center gap-2 rounded-xl bg-surface-gray-2 px-4 py-3"
									data-unfinished
								>
									<span class="min-w-40 flex-1 text-p-base text-ink-gray-9">
										You have an unfinished setup from {{ unfinishedAt }}.
									</span>
									<Button
										data-continue
										label="Continue"
										variant="solid"
										@click="unfinished = false"
									/>
									<Button
										data-start-over
										label="Start over"
										:loading="starting"
										:disabled="busy"
										@click="startOver"
									/>
								</div>
								<p
									v-if="resumeLine && cur === resumeStep"
									class="text-p-sm text-ink-gray-7"
									data-resume
								>
									{{ resumeLine }}
								</p>
								<div
									v-if="stepFailed"
									class="flex flex-col items-start gap-3 rounded-xl bg-surface-gray-2 p-4"
									data-load-failed
								>
									<span class="text-p-base text-ink-gray-9"
										>This step did not load.</span
									>
									<Button
										data-retry
										label="Retry"
										:loading="busy"
										@click="retryStep"
									/>
								</div>
								<div v-else class="cv-in" :key="cur">
									<StepReadYou
										v-if="cur === 1"
										:setup="setup"
										:busy="busy"
										@read="act(api.readYou)"
									/>
									<StepDay
										v-else-if="cur === 2"
										ref="stepRef"
										:setup="setup"
										:busy="busy"
										:updating="updating"
										@save="onParts"
										@typed="(t) => (dayTyped = t)"
									/>
									<StepFlows
										v-else-if="cur === 3"
										:setup="setup"
										:busy="busy"
										@change="onFlow"
									/>
									<StepMatch
										v-else-if="cur === 4"
										ref="stepRef"
										:setup="setup"
										:offers="offers"
										:questions="questions"
										:busy="busy"
										:at-cap="atCap"
										:limit="limits.max_per_owner"
										:chosen="!!(picked || addTo || setup.template)"
										@choose="onChoose"
										@choose-agent="onChooseAgent"
										@browse="browseTemplates"
										@save="onMatchSave"
									/>
									<StepQuestions
										v-else-if="cur === 5"
										ref="stepRef"
										:setup="setup"
										:busy="busy"
										@save="onAnswer"
										@look="(v) => (draftLook = v)"
										@invalid="(m) => (error = m)"
									/>
									<StepCheck
										v-else
										:setup="setup"
										:busy="busy"
										:connecting="connecting"
										:add-to="addTo"
										:edit="editing ? setup.edit : null"
										:stacks="stackTitles"
										@connect="onConnect"
										@goto="(s) => (cur = s)"
										@plan="onPlan"
									/>
								</div>
							</template>
							<p
								v-if="hintShown"
								class="mt-auto text-p-sm text-ink-gray-7"
								data-hint
							>
								{{ nextHint }}
							</p>
							<ErrorMessage :message="error" />
						</div>
					</Transition>
				</div>
				<div
					class="flex shrink-0 items-center gap-2 border-t border-outline-gray-1 px-6 py-4"
					data-foot
				>
					<span class="flex items-center gap-1.5 text-p-sm text-ink-gray-7" data-saved>
						<FeatherIcon
							v-if="showSaved"
							name="check"
							class="size-3.5 shrink-0 text-ink-green-3"
						/>
						<template v-if="phase === 'building'">
							{{
								addTo
									? "You can close this. The new work will still be added."
									: "You can close this. Your agent will still be made."
							}}
						</template>
						<template v-else-if="failed">Your agent was not made.</template>
						<template v-else-if="showSaved">
							<span class="hidden sm:inline"
								>Saved. You can close and come back.</span
							>
							<span class="sm:hidden">Saved</span>
						</template>
					</span>
					<span class="flex-1" />
					<template v-if="phase !== 'building'">
						<Button
							v-if="cur > (editing ? 5 : 1)"
							label="Back"
							:disabled="creating"
							@click="back"
						/>
						<Button
							v-if="cur < 6"
							ref="nextBtn"
							variant="solid"
							label="Next"
							:loading="busy"
							:disabled="!setup || !!nextHint || busy || updating || stepFailed"
							@click="next"
						/>
						<Button
							v-else
							variant="solid"
							:label="
								editing
									? creating
										? 'Saving'
										: 'Save'
									: failed
									? 'Try again'
									: creating
									? 'Creating'
									: addTo
									? `Add to ${addTo.agent_name}`
									: 'Create agent'
							"
							:loading="creating"
							:disabled="!canCreate"
							@click="create"
						/>
					</template>
				</div>
			</div>
		</template>
	</Dialog>
</template>

<script setup>
import { signIn } from "@/components/settings/oauthSignin";
// New agent: the setup flow in one Dialog, 6 steps. The server owns the setup row and its `step`;
// every call returns the setup view and the dialog shows what it says. Progress is saved per step,
// so closing and coming back resumes. Create asks the server, which runs the gate again.
import { computed, nextTick, onBeforeUnmount, ref, watch } from "vue";
import { useRouter } from "vue-router";
import { Button, Dialog, ErrorMessage, FeatherIcon, LoadingIndicator } from "frappe-ui";
import * as api from "@/api/agentCreation";
import { getAgentLimits } from "@/api/agentsFramework";
import { AVATAR_COLORS } from "@/lib/agentAvatar";
import { errMessage } from "@/lib/errors";
import { formatDate, timeAgo } from "@/utils/datetime";
import AgentAvatar from "./AgentAvatar.vue";
import StepReadYou from "./setup/StepReadYou.vue";
import StepDay from "./setup/StepDay.vue";
import StepFlows from "./setup/StepFlows.vue";
import StepMatch from "./setup/StepMatch.vue";
import StepQuestions from "./setup/StepQuestions.vue";
import StepCheck from "./setup/StepCheck.vue";
import StepSkeleton from "./setup/StepSkeleton.vue";
import {
	STEP_NAMES,
	UNFINISHED_AFTER_MS,
	connectKey,
	hasSavedAnswer,
	missingApproverHint,
	savedAgoMs,
	scanIsStale,
} from "./setup/steps";

const props = defineProps({
	modelValue: { type: Boolean, default: false },
	// where the person opened it: "page" (Agents page) or "home" (empty Agents home)
	door: { type: String, default: "page" },
	// a starter job picked on the empty page: the first words of "your day"
	job: { type: String, default: "" },
	// change the rules of one of her agents: {name, agent_name}. Only Name and rules, then the check.
	editAgent: { type: Object, default: null },
	// a template picked on the Templates page: {id, name}. The dialog opens on Start from with it
	// chosen and its questions at their defaults.
	template: { type: Object, default: null },
});
const emit = defineEmits(["update:modelValue", "created", "edited"]);
const editing = computed(() => !!props.editAgent);
const router = useRouter();

const HOLD_MS = 600; // the grown face stays at least this long
const TEAL = AVATAR_COLORS.find((c) => c.label === "Teal").value; // the default face colour
const LAST = STEP_NAMES.length;
// Edit mode is two steps, Rules then Check (the setup's steps 5 and 6).
const EDIT_NAMES = ["Rules", "Check"];
const shownNames = computed(() => (editing.value ? EDIT_NAMES : STEP_NAMES));
const shownStep = computed(() => (editing.value ? Math.max(cur.value - 4, 1) : cur.value));
const stepName = computed(() => shownNames.value[shownStep.value - 1]);

const setup = ref(null);
const cur = ref(1);
const resumeStep = ref(0);
const offers = ref(null);
const questions = ref([]);
const stepRef = ref(null);
const busy = ref(false);
const updating = ref(false); // the Your day list is being updated from her words
const unfinished = ref(false); // an older open setup was resumed: Continue or Start over
const starting = ref(false);
const creating = ref(false);
const failed = ref(false);
const phase = ref("steps"); // "steps" | "building"
const error = ref("");
const addTo = ref(null); // an existing agent the person chose on step 4: {name, agent_name}
const connecting = ref("");
const nextBtn = ref(null);
const stepFailed = ref(false); // the step's own load failed: Retry, never an empty step
const dayTyped = ref(""); // what is typed on Your day, saved or not
let dayTimer = null; // the pending save of the typed day
let dayPending = null; // typed text whose list update is waiting for her to stop typing
let dayUpdate = null; // the list update in flight
let daySaved = ""; // the last typed text the server holds for this setup
const picked = ref(false); // a choice was made on Start from
// the most agents one person can have: at the limit only "Add to" is open (a new agent is not)
const limits = ref({ can_create: true, max_per_owner: 0 });
const atCap = computed(() => limits.value.can_create === false);

// One server call at a time: two saves of the same setup row at once make the database refuse one.
let tail = Promise.resolve();
function serial(fn) {
	const run = tail.then(fn, fn);
	tail = run.catch(() => {});
	return run;
}

// What step 5 holds right now (typed, not saved yet): the header follows it.
const draftLook = ref(null);
const live = computed(() => (cur.value === 5 && phase.value === "steps" ? draftLook.value : null));
const look = computed(() => {
	const id = (setup.value && setup.value.identity) || {};
	const d = live.value;
	return {
		shape: (d && d.shape) || id.avatar_shape || "circle",
		color: (d && d.color) || id.avatar_color || TEAL,
	};
});
const title = computed(() => {
	if (props.editAgent) return `Change rules of ${props.editAgent.agent_name}`;
	if (addTo.value) return `Add to ${addTo.value.agent_name}`;
	const id = (setup.value && setup.value.identity) || {};
	const typed = live.value ? live.value.name : "";
	return typed || id.agent_name || "New agent";
});
const blockers = computed(() => {
	const g = setup.value && setup.value.gate;
	return g && "passed" in g ? (g.hard || []).filter((r) => r.ok !== true) : null;
});
const canCreate = computed(
	() =>
		!!setup.value &&
		(editing.value || blockers.value !== null) &&
		(editing.value || !blockers.value.length) &&
		!busy.value
);
// When the resumed setup was saved, as it was on open (a re-read of the profile saves it again).
const resumedAt = ref("");
const resumeLine = computed(() => {
	if (!resumeStep.value || !setup.value) return "";
	const saved = resumedAt.value ? `, saved ${timeAgo(resumedAt.value)}` : "";
	return `You stopped at ${STEP_NAMES[resumeStep.value - 1]}${saved}`;
});

const unfinishedAt = computed(() =>
	resumedAt.value ? formatDate(resumedAt.value, "MMM D, h:mm A") : "earlier"
);
// An open setup with any saved answer that was started more than a minute ago. The start time
// (not the last save) decides: opening the wizard saves the row again (a re-read of her work), which
// would make an old setup look new.
const isUnfinished = (s) =>
	hasSavedAnswer(s) && savedAgoMs(s.created || s.modified) > UNFINISHED_AFTER_MS;

// Why Next is closed, in one plain line ("" when it is open). Each step has its minimum.
// What the agent will know: the stacks of the template she picked plus the ones the server picks from her work
const stackTitles = computed(() => {
	const t = ((offers.value && offers.value.templates) || []).find(
		(x) => x.template === (setup.value && setup.value.template)
	);
	const list = [...((t && t.stacks) || []), ...((setup.value && setup.value.stacks) || [])];
	const titles = list
		.map((x) => (typeof x === "string" ? x : x.title || x.name))
		.filter(Boolean);
	return [...new Set(titles)];
});
const showSaved = computed(() => phase.value === "steps" && !failed.value && !editing.value);
// the hint lives in the body; Your workflows already says it in red next to the missing approver
const hintShown = computed(
	() =>
		phase.value === "steps" &&
		!!nextHint.value &&
		!(cur.value === 3 && nextHint.value === missingApproverHint(setup.value.parts))
);
const nextHint = computed(() => {
	if (!setup.value || editing.value || phase.value !== "steps") return "";
	const parts = setup.value.parts || [];
	if (cur.value === 2 && !dayTyped.value.trim()) return "Write a line about your day to go on.";
	if (cur.value === 3 && !parts.some((p) => p.included))
		return "Tick at least one part of your work to go on.";
	if (cur.value === 3) return missingApproverHint(parts);
	if (cur.value === 4 && !(picked.value || addTo.value || setup.value.template))
		return "Pick where to start to go on.";
	return "";
});

function take(res) {
	if (res && res.parts) setup.value = res;
}
const fail = (e) => (error.value = errMessage(e));

// One server call: busy while it runs, the server's words on a failure, the new view kept.
async function act(fn, ...args) {
	busy.value = true;
	error.value = "";
	try {
		const name = setup.value.name;
		take(await serial(() => fn(name, ...args)));
		return true;
	} catch (e) {
		fail(e);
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
	phase.value = "steps";
	creating.value = false;
	failed.value = false;
	resumeStep.value = 0;
	resumedAt.value = "";
	unfinished.value = false;
	addTo.value = null;
	draftLook.value = null;
	stepFailed.value = false;
	dayTyped.value = "";
	daySaved = "";
	clearTimeout(dayTimer);
	picked.value = false;
	getAgentLimits()
		.then((l) => l && (limits.value = l))
		.catch(() => {});
	try {
		if (props.editAgent) {
			take(await api.startEdit(props.editAgent.name));
			cur.value = 5;
			return;
		}
		take(await api.start(props.door));
		unfinished.value = isUnfinished(setup.value);
		resumedAt.value = setup.value.modified || "";
		if (props.job && !setup.value.day_text) setup.value.day_text = props.job;
		const step = Math.min(Math.max(setup.value.step || 1, 1), LAST);
		cur.value = step;
		if (step > 1) {
			resumeStep.value = step;
			// the read of her work is older than an hour: read it again, whatever step she is on
			if (scanIsStale((setup.value.profile || {}).looked_up_at)) await act(api.readYou);
		} else await enter(1); // a new agent opens on About you (Kavin 12-18: no Start from screen first)
		await restoreAddTo();
		if (props.template) {
			unfinished.value = false; // she chose a template: the older setup carries on under it
			await startFromTemplate(props.template);
		}
	} catch (e) {
		fail(e);
	}
}

// "Use" on the Templates page: the setup opens on Start from with this template picked (its
// questions then show at their defaults).
async function startFromTemplate(t) {
	if (!(await loadOffers())) return;
	const list = offers.value.templates || [];
	if (!list.some((x) => x.template === t.id))
		offers.value = {
			...offers.value,
			templates: [{ template: t.id, title: t.name }, ...list],
		};
	await onChoose(t.id);
	cur.value = 4;
}

// "Browse all templates": the dialog closes (it saves where she is) and the Templates page opens.
async function browseTemplates() {
	await onDialog(false);
	router.push({ name: "AgentsTemplates" });
}

// A setup that was adding to one of her agents comes back doing so.
async function restoreAddTo() {
	const id = ((setup.value && setup.value.answers) || {}).add_to;
	if (!id) return;
	try {
		const res = await api.match(setup.value.name);
		offers.value = res.offers || { agents: [], templates: [] };
		const a = offers.value.agents.find((x) => x.name === id);
		if (a) addTo.value = { name: a.name, agent_name: a.agent_name };
	} catch {
		// the choice shows again on step 4
	}
}

watch(
	() => props.modelValue,
	(on) => on && open(),
	{ immediate: true }
);

// a step reads what it needs when it is shown
async function enter(step) {
	if (!setup.value) return;
	error.value = "";
	stepFailed.value = false;
	const p = setup.value.profile || {};
	let ok = true;
	if (step === 1 && (readFresh || scanIsStale(p.looked_up_at))) {
		readFresh = false;
		ok = await act(api.readYou);
	} else if (step === 2 && !(setup.value.parts || []).length)
		ok = await act(api.proposeParts, setup.value.day_text || "");
	else if (step === 4) {
		ok = await loadOffers();
		if (ok && (await skipStartFrom())) return;
	} else if (step === 6 && !editing.value) await act(api.runGate);
	stepFailed.value = !ok;
}
const retryStep = () => enter(cur.value);
async function retryOpen() {
	starting.value = true;
	try {
		await open();
	} finally {
		starting.value = false;
	}
}
// Start over reads the person again (the last read is reused for a day otherwise).
let readFresh = false;
async function startOver() {
	starting.value = true;
	try {
		await serial(() => api.abandon(setup.value.name));
		readFresh = true;
		await open();
	} catch (e) {
		fail(e);
	} finally {
		readFresh = false;
		starting.value = false;
	}
}
watch(cur, (s) => {
	if (s !== 1) enter(s);
	syncStep(s);
});

// The step she is on is kept on the setup, so coming back opens on it (not one later).
function syncStep(s) {
	if (!setup.value || phase.value !== "steps" || !props.modelValue || editing.value) return;
	return serial(() => api.setStep(setup.value.name, s)).catch(() => {});
}
async function back() {
	// adding to an agent has no step 5: the agent keeps its own name, look and rules
	// Start from was skipped (nothing fits her work): Back from step 5 goes to step 3
	if (
		cur.value === 5 &&
		!editing.value &&
		!addTo.value &&
		!setup.value.template &&
		!atCap.value
	) {
		if (!offers.value) await loadOffers();
		if (offers.value && startFromEmpty()) {
			cur.value = 3;
			return;
		}
	}
	cur.value = cur.value === 6 && addTo.value ? 4 : cur.value - 1;
}

// The first focus goes to the step's first field (step 1: Next), not to Close.
async function focusFirst() {
	await nextTick();
	await nextTick();
	if (cur.value === 1) {
		const el = nextBtn.value && (nextBtn.value.$el || nextBtn.value);
		return el && el.focus && el.focus();
	}
	const root = document.querySelector("[data-step]");
	const f = root && root.querySelector("textarea, input:not([type=checkbox]), select");
	if (f) f.focus();
}
watch(
	() => [!!setup.value, cur.value, props.modelValue],
	([ready, , on]) => ready && on && focusFirst()
);

// The typed day is kept when the dialog closes, even if "Update the list" was never pressed.
async function saveDay() {
	clearTimeout(dayTimer);
	const t = cur.value === 2 && stepRef.value && stepRef.value.dayText && stepRef.value.dayText();
	if (t === undefined || t === null || t === false || !setup.value) return;
	if (t.trim() === (setup.value.day_text || "").trim()) return;
	try {
		take(await serial(() => api.saveDay(setup.value.name, t)));
		daySaved = t.trim();
	} catch {
		// the text stays on the step; closing must not fail
	}
}
// "Saved. You can close and come back." must be true: the typed day is written a moment after the
// last key (not shown back to the step). Closing or Next save it too. Once she has written a few
// words and stops typing, the list of work parts follows her words (that call saves the text too).
const DAY_SAVE_MS = 800;
const DAY_LIST_MS = 1000;
const DAY_LIST_MIN_WORDS = 3;
const wordCount = (t) => t.trim().split(/\s+/).filter(Boolean).length;
const dayChanged = (t) =>
	!(t.trim() === (setup.value.day_text || "").trim() || t.trim() === daySaved);
watch(dayTyped, (t) => {
	clearTimeout(dayTimer);
	dayPending = null;
	if (!setup.value || editing.value || cur.value !== 2 || !dayChanged(t)) return;
	const name = setup.value.name;
	const listing = wordCount(t) >= DAY_LIST_MIN_WORDS;
	dayPending = listing ? t : null;
	dayTimer = setTimeout(
		async () => {
			if (!setup.value || setup.value.name !== name || phase.value !== "steps") return;
			if (listing) return autoPropose(t);
			try {
				await serial(() => api.saveDay(name, t));
				daySaved = t.trim();
			} catch {
				// the text stays on the step; Next and Close try again
			}
		},
		listing ? DAY_LIST_MS : DAY_SAVE_MS
	);
});
onBeforeUnmount(() => clearTimeout(dayTimer));

async function onDialog(v) {
	if (!v && editing.value) return emit("update:modelValue", false);
	if (!v) {
		await saveDay();
		if (setup.value && phase.value === "steps")
			await serial(() => api.setStep(setup.value.name, cur.value)).catch(() => {});
	}
	emit("update:modelValue", v);
}

// Nothing fits her work (no agent of hers, no template): "Start from scratch" is chosen for her and
// the step is skipped; Back from Check/Name goes to step 3. Not at the agent limit (that screen
// says why she cannot make a new one) and not for a template picked on the Templates page.
const startFromEmpty = () => {
	const o = offers.value || {};
	return !(o.agents || []).length && !(o.templates || []).length;
};
async function skipStartFrom() {
	if (!startFromEmpty() || atCap.value || editing.value || setup.value.template || addTo.value)
		return false;
	if (!(await onChoose(""))) return false;
	cur.value = 5;
	return true;
}

async function loadOffers() {
	try {
		if (!offers.value) {
			const res = await api.match(setup.value.name);
			offers.value = res.offers || { agents: [], templates: [] };
		}
		if (setup.value.template)
			questions.value = (await api.templateQuestions(setup.value.name)) || [];
		return true;
	} catch (e) {
		fail(e);
		return false;
	}
}

async function next() {
	error.value = "";
	unfinished.value = false; // going on is choosing Continue
	if (cur.value === 3 && !(setup.value.parts || []).some((p) => p.included)) {
		error.value = "Pick at least one part of your work first.";
		return;
	}
	if (cur.value === 4 && atCap.value && !addTo.value) {
		error.value = "Pick one of your agents to add this work to.";
		return;
	}
	if (stepRef.value && stepRef.value.save) {
		await settleDay();
		await saveDay();
		return stepRef.value.save();
	}
	cur.value++;
}

// The server moves a setup's step on when a step's work is done (the list made, a flow saved), but
// the person is still on that step: the step she is on is written back, so a resume lands on it.
function holdStep() {
	return syncStep(cur.value);
}
// The Your day list follows her words: one update at a time, her unsaved ticks go along.
function autoPropose(text) {
	clearTimeout(dayTimer);
	dayPending = null;
	if (!setup.value) return Promise.resolve(false);
	const name = setup.value.name;
	const ticks = (stepRef.value && stepRef.value.ticks && stepRef.value.ticks()) || [];
	updating.value = true;
	error.value = "";
	dayUpdate = serial(() => api.proposeParts(name, text, ticks))
		.then((res) => {
			if (!setup.value || setup.value.name !== name) return false;
			take(res);
			daySaved = (text || "").trim();
			holdStep();
			return true;
		})
		.catch((e) => (fail(e), false))
		.finally(() => (updating.value = false));
	return dayUpdate;
}

// Next waits for the list: a typed day not listed yet is listed now, a running update is awaited.
async function settleDay() {
	if (dayPending !== null) await autoPropose(dayPending);
	else if (dayUpdate) await dayUpdate;
}

async function onParts(list) {
	if (!list.some((p) => p.included))
		return (error.value = "Tick at least one part of your work.");
	if (await act(api.setParts, list)) {
		offers.value = null;
		cur.value = 3;
	}
}

// A chooser change on step 3 is saved at once.
async function onFlow(work_part, transitions) {
	if (await act(api.setFlow, work_part, transitions)) {
		offers.value = null;
		holdStep();
	}
}

async function onChooseAgent(a) {
	picked.value = true;
	questions.value = [];
	if (await act(api.chooseAgent, a.name)) {
		addTo.value = { name: a.name, agent_name: a.agent_name };
		holdStep();
	}
}
async function onChoose(template) {
	picked.value = true;
	questions.value = [];
	if (addTo.value) {
		// a template or blank replaces the agent that was chosen
		if (!(await act(api.chooseAgent, ""))) return false;
		addTo.value = null;
	}
	if (!(await act(api.chooseTemplate, template))) return false;
	holdStep();
	try {
		if (template) questions.value = (await api.templateQuestions(setup.value.name)) || [];
	} catch (e) {
		fail(e);
	}
	return true;
}
async function onMatchSave(answers) {
	if (!Object.keys(answers).length || (await act(api.answer, answers)))
		cur.value = addTo.value ? 6 : 5;
}
async function onAnswer(answers) {
	if (await act(api.answer, answers)) cur.value = 6;
}

async function onPlan(key, change) {
	const plan = (setup.value.routine_plan || []).map((r) => ({
		key: r.key,
		when: r.key === key && change.when !== undefined ? change.when : r.when,
		enabled: r.key === key && change.enabled !== undefined ? change.enabled : !!r.enabled,
	}));
	// a routine off or moved can drop a blocker (its app), so the gate runs again
	if (await act(api.setPlan, plan)) await act(api.runGate);
}

// Connect: the shared sign-in helper opens the tab (opener nulled), starts the vendor flow and
// polls; when it is done the gate runs again.
async function onConnect(row) {
	connecting.value = connectKey(row);
	try {
		await connect(row);
	} finally {
		connecting.value = "";
	}
}
async function connect(row) {
	const res = await signIn(
		async () => {
			if (row.connector) return row.connector;
			const out = await api.connectUrl(setup.value.name, row.app);
			return out && out.connector;
		},
		{ label: row.label }
	);
	if (res && res.status === "error") error.value = res.message;
	await act(api.runGate);
}

const wait = (ms) => new Promise((r) => setTimeout(r, ms));

async function saveEdit() {
	creating.value = true;
	error.value = "";
	try {
		const res = await api.saveEdit(setup.value.name);
		emit("edited", res);
		emit("update:modelValue", false);
	} catch (e) {
		fail(e);
	} finally {
		creating.value = false;
	}
}

async function create() {
	if (editing.value) return saveEdit();
	creating.value = true;
	failed.value = false;
	error.value = "";
	try {
		const res = await api.create(setup.value.name);
		if (!res.created) {
			take(res.setup);
			if (setup.value && res.gate) setup.value.gate = res.gate;
			failed.value = true;
			error.value = "The check did not pass. Fix what is marked first.";
			return;
		}
		phase.value = "building";
		await wait(HOLD_MS);
		emit("created", res.agent, {
			added: !!res.added,
			routines: res.routines || 0,
			agent_name: res.agent_name || "",
		});
		emit("update:modelValue", false);
	} catch (e) {
		failed.value = true;
		phase.value = "steps";
		fail(e);
	} finally {
		creating.value = false;
	}
}
</script>

<style scoped>
.cv-fade-enter-active,
.cv-fade-leave-active {
	transition: opacity 150ms ease;
}
.cv-fade-enter-from,
.cv-fade-leave-to {
	opacity: 0;
}
.cv-in {
	animation: cv-in 200ms ease-out;
}
@keyframes cv-in {
	from {
		opacity: 0;
	}
	to {
		opacity: 1;
	}
}
.cv-grow {
	animation: cv-grow 300ms ease-out;
	transform: scale(1.6);
}
@keyframes cv-grow {
	from {
		transform: scale(1);
	}
	to {
		transform: scale(1.6);
	}
}
@media (prefers-reduced-motion: reduce) {
	.cv-grow {
		animation: none;
	}
}
</style>
