<template>
	<div class="flex h-full min-h-0 flex-col bg-surface-white" data-agent-practice>
		<!-- After a run: what the report says (the side panel holds the steps). -->
		<div
			v-if="status === 'done' || status === 'error'"
			class="shrink-0 border-b bg-surface-gray-2 px-5 py-2.5 text-p-base text-ink-gray-8"
			data-practice-banner
		>
			<span data-banner-text>{{ banner }}</span>
		</div>

		<div class="min-h-0 flex-1 overflow-y-auto">
			<div class="mx-auto flex max-w-[720px] flex-col gap-4 px-5 py-6">
				<section
					v-if="status === 'none' || status === 'running'"
					data-practice-card
					class="mt-6 flex flex-col items-start gap-3 rounded-xl border p-5"
				>
					<h2 class="text-lg font-semibold text-ink-gray-9">
						{{
							agent.draft ? "Practise before you chat" : "Practise the new routines"
						}}
					</h2>
					<p class="text-p-base text-ink-gray-8">
						Your agent runs its {{ routineWords }} on your real records, as you. It
						stops before it saves or sends anything. Then you mark each one right or
						wrong.
					</p>
					<div class="flex items-center gap-3">
						<Button
							v-if="status === 'none'"
							ref="runBtn"
							data-run-practice
							variant="solid"
							iconLeft="play"
							label="Run practice"
							:loading="starting"
							@click="run"
						/>
						<Button
							v-else
							data-run-practice
							variant="solid"
							label="Running"
							loading
							disabled
						/>
						<span class="text-p-sm text-ink-gray-7">Usually under a minute</span>
					</div>
					<ErrorMessage data-practice-load-error :message="loadError" />
				</section>

				<template v-if="status === 'none' || status === 'running'">
					<section
						v-if="madeRoutines.length || madeApps.length || leftOut.length"
						data-made-with
					>
						<h3 class="mb-1.5 text-p-sm font-medium text-ink-gray-7">
							It was made with
						</h3>
						<div class="divide-y divide-outline-gray-1 rounded-xl bg-surface-gray-2">
							<div
								v-for="r in madeRoutines"
								:key="r.routine"
								class="flex items-start gap-3 px-4 py-2.5"
							>
								<FeatherIcon name="clock" class="mt-0.5 size-4 text-ink-gray-6" />
								<div class="min-w-0">
									<div class="text-p-base text-ink-gray-9">{{ r.title }}</div>
									<div class="text-p-sm text-ink-gray-7">{{ r.when_words }}</div>
								</div>
							</div>
							<div
								v-for="a in madeApps"
								:key="a.key"
								class="flex items-start gap-3 px-4 py-2.5"
							>
								<img
									v-if="a.icon"
									:src="a.icon"
									alt=""
									class="mt-0.5 size-4 shrink-0 rounded-sm object-contain"
								/>
								<FeatherIcon
									v-else
									:name="appIcon(a)"
									class="mt-0.5 size-4 text-ink-gray-6"
								/>
								<div class="text-p-base text-ink-gray-9">
									{{ a.label }}
									<span class="text-ink-gray-7">
										{{ a.connected ? "Connected" : "Not connected" }}
									</span>
								</div>
							</div>
						</div>
						<p
							v-if="leftOut.length"
							class="mt-1.5 text-p-sm text-ink-gray-6"
							data-left-out
						>
							Not in this practice: {{ leftOut.join(", ") }}
						</p>
					</section>
					<section v-if="readsAs.length" data-reads-as>
						<h3 class="mb-1.5 text-p-sm font-medium text-ink-gray-7">
							The practice reads, as you
						</h3>
						<div class="divide-y divide-outline-gray-1 rounded-xl bg-surface-gray-2">
							<div v-for="(l, i) in readsAs" :key="i" class="px-4 py-2.5">
								<div class="text-p-base text-ink-gray-9">{{ l.title }}</div>
								<div v-if="l.sub" class="text-p-sm text-ink-gray-7">
									{{ l.sub }}
								</div>
							</div>
						</div>
					</section>
					<section v-if="willNot.length" data-will-not>
						<h3 class="mb-1.5 text-p-sm font-medium text-ink-gray-7">It will not</h3>
						<div class="divide-y divide-outline-gray-1 rounded-xl bg-surface-gray-2">
							<div
								v-for="(l, i) in willNot"
								:key="i"
								class="flex items-start gap-3 px-4 py-2.5"
							>
								<FeatherIcon name="x" class="mt-0.5 size-4 text-ink-red-4" />
								<div>
									<div class="text-p-base text-ink-gray-9">{{ l.title }}</div>
									<div v-if="l.sub" class="text-p-sm text-ink-gray-7">
										{{ l.sub }}
									</div>
								</div>
							</div>
						</div>
					</section>
				</template>

				<AgentPracticeReport
					v-else
					:report="report"
					:busy="busy"
					@mark="mark"
					@turn-off="turnOff"
					@run="run"
					@connect="connect"
					@change="changeRules"
					@open-settings="openSettings"
				/>
				<AgentSettingsDialog
					v-if="settingsOpen && !outside"
					v-model="settingsOpen"
					:agent="agent"
					:thread="false"
					@updated="emit('edited')"
				/>
				<AgentSetupDialog
					v-if="editOpen && !outside"
					v-model="editOpen"
					:edit-agent="{ name: agent.name, agent_name: agent.agent_name || agent.name }"
					@edited="edited"
				/>
			</div>
		</div>

		<!-- The chat is locked until the practice passes. -->
		<div v-if="agent.draft" class="shrink-0 px-5 pb-5 pt-2">
			<div
				data-locked-composer
				class="mx-auto flex max-w-[720px] items-center gap-2 rounded-2xl border border-dashed px-4 py-3 text-p-base text-ink-gray-7"
			>
				<FeatherIcon name="lock" class="size-4 shrink-0 text-ink-gray-6" />
				{{ composerText(report) }}
			</div>
		</div>
	</div>
</template>

<script setup>
// The practice before the first chat of a draft agent. The agent runs each routine that is on
// against the person's real records and stops before it saves or sends anything. The person marks
// each routine right or wrong; the chat opens when every routine still on is right. Until then the
// composer is a locked line. The report comes from the server; this page polls while it runs.
import { computed, nextTick, onBeforeUnmount, ref, watch } from "vue";
import { Button, ErrorMessage, FeatherIcon, toast } from "frappe-ui";
import * as api from "@/api/agentPractice";
import { bannerText, chatOnly, composerText, lines } from "@/lib/agentPractice";
import { errHtml } from "@/lib/errors";
import { signIn } from "@/components/settings/oauthSignin";
import AgentPracticeReport from "./AgentPracticeReport.vue";
import AgentSetupDialog from "./AgentSetupDialog.vue";
import AgentSettingsDialog from "./AgentSettingsDialog.vue";

const props = defineProps({
	agent: { type: Object, required: true },
	// put the keyboard focus on Run practice (the person just made the agent)
	autofocus: { type: Boolean, default: false },
	// true when a Dialog holds this page: the host closes it, then opens the rules (one dialog at a time)
	outside: { type: Boolean, default: false },
});
// chat-open: the report says the chat can open now
const emit = defineEmits(["chat-open", "edited", "change-rules", "open-settings"]);

const POLL_MS = 2000;
const LOAD_ERROR = "The practice could not be loaded. It will try again in a moment.";

const report = ref({ status: "none" });
const loadError = ref("");
const starting = ref(false);
const busy = ref("");
const editOpen = ref(false);
const settingsOpen = ref(false);
function openSettings() {
	if (props.outside) emit("open-settings");
	else settingsOpen.value = true;
}
function changeRules() {
	if (props.outside) emit("change-rules");
	else editOpen.value = true;
}
function edited() {
	toast.success("Rules saved");
	emit("edited");
}
const runBtn = ref(null);

const status = computed(() => report.value.status || "none");
const banner = computed(() => bannerText(report.value));
const madeRoutines = computed(() => report.value.made_with?.routines || []);
const routineWords = computed(() => {
	// only the routines that are ON are practised: count those, never the agent's whole list
	const n =
		report.value.routines_on ?? (madeRoutines.value.length || props.agent.routines_count || 0);
	return n === 1 ? "routine" : n ? `${n} routines` : "routines";
});
const leftOut = computed(() => report.value.made_with?.left_out || []);
const madeApps = computed(() => report.value.made_with?.apps || []);
// The app's own icon when the server sends one; a mail icon only for Gmail; else a link icon.
const appIcon = (a) => (/gmail/i.test(`${a.key || ""} ${a.label || ""}`) ? "mail" : "link");
const readsAs = computed(() => lines(report.value.reads_as));
const willNot = computed(() => lines(report.value.will_not));

let timer = null;
let gone = false;
let epoch = 0;

function take(res) {
	if (gone || !res || typeof res !== "object" || !res.status) return false;
	report.value = res;
	clearTimeout(timer);
	if (res.status === "running") timer = setTimeout(poll, POLL_MS);
	return true;
}

async function poll() {
	const mine = epoch;
	try {
		const res = await api.practice(props.agent.name);
		if (mine === epoch) take(res);
	} catch (e) {
		if (mine === epoch) {
			// plain words in the card, never the server's raw refusal (e.g. "Not permitted")
			loadError.value = LOAD_ERROR;
			timer = setTimeout(poll, POLL_MS);
		}
	}
}

async function load() {
	epoch++;
	clearTimeout(timer);
	report.value = { status: "none" };
	loadError.value = "";
	await poll();
	if (props.autofocus) focusRun();
}

async function focusRun() {
	await nextTick();
	const el = runBtn.value?.$el || runBtn.value;
	el?.focus?.();
}

// One server call; the answer is the new report.
async function act(key, fn) {
	busy.value = key;
	loadError.value = "";
	try {
		const res = await fn();
		if (!take(res)) await poll();
	} catch (e) {
		toast.error(errHtml(e));
	} finally {
		busy.value = "";
	}
}

async function run() {
	starting.value = true;
	await act("run", () => api.practiceStart(props.agent.name));
	starting.value = false;
}
const mark = (routine, verdict) =>
	act("mark", () => api.practiceMark(props.agent.name, routine, verdict));
const turnOff = (routine) => act("off", () => api.practiceTurnOff(props.agent.name, routine));

// The app sign-in runs in its own tab (the shared helper opens it). A connector the report
// does not name is asked for in the same click.
async function connect(app) {
	busy.value = "connect";
	try {
		const target =
			app.connector ||
			(async () => (await api.connectApp(props.agent.name, app.app)).connector);
		const res = await signIn(target, { label: app.label });
		if (res?.status === "connected") await poll();
		else if (res?.status === "error") toast.error(res.message);
	} catch (e) {
		toast.error(errHtml(e));
	} finally {
		busy.value = "";
	}
}

watch(
	() => !!report.value.chat_open || chatOnly(report.value),
	(open) => open && emit("chat-open"),
	{ immediate: true }
);
watch(() => props.agent.name, load, { immediate: true });
onBeforeUnmount(() => {
	gone = true;
	clearTimeout(timer);
});
</script>
