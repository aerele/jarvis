<template>
	<div class="flex h-full flex-col overflow-hidden">
		<LayoutHeader>
			<template #left-header>
				<Breadcrumbs
					:items="[
						{ label: 'Skills', route: { name: 'SkillsList' } },
						{ label: 'Behavioural learning' },
					]"
				/>
			</template>
			<template #right-header>
				<Button
					variant="ghost"
					label="How it works"
					iconLeft="book-open"
					@click="guideOpen = true"
				/>
				<Button
					icon="refresh-cw"
					variant="ghost"
					:tooltip="'Refresh'"
					@click="reloadAll"
				/>
				<Button
					v-if="canAdmin"
					variant="subtle"
					:label="status.latestRun ? 'Run analysis now' : 'Run first analysis now'"
					iconLeft="play"
					:loading="runningNow"
					@click="runNow"
				/>
			</template>
		</LayoutHeader>

		<div class="min-h-0 flex-1 overflow-y-auto">
			<div class="flex w-full flex-col gap-6 px-5 py-4">
				<!-- Sub-view chips: Settings (admin-only), Skill candidates, Auto-filling -->
				<div class="flex flex-wrap items-center gap-2">
					<Button
						v-if="canAdmin"
						label="Settings"
						:variant="section === 'settings' ? 'solid' : 'subtle'"
						@click="section = 'settings'"
					/>
					<Button
						:label="
							pendingCandidates
								? `Skill candidates · ${pendingCandidates}`
								: 'Skill candidates'
						"
						:variant="section === 'candidates' ? 'solid' : 'subtle'"
						@click="section = 'candidates'"
					/>
					<Button
						label="Auto-filling"
						:variant="section === 'autofill' ? 'solid' : 'subtle'"
						@click="section = 'autofill'"
					/>
					<Button
						v-if="section === 'candidates'"
						class="ml-auto"
						:label="candidatesHistory ? 'Back to candidates' : 'History'"
						:icon-left="candidatesHistory ? 'arrow-left' : 'clock'"
						variant="subtle"
						@click="candidatesHistory = !candidatesHistory"
					/>
					<Button
						v-else-if="canAdmin"
						class="ml-auto"
						:label="section === 'runs' ? 'Back to settings' : 'Past runs'"
						:icon-left="section === 'runs' ? 'arrow-left' : 'clock'"
						variant="subtle"
						:loading="runs.loading"
						@click="toggleRuns"
					/>
				</div>
				<div class="flex empty:hidden">
					<SyncPill ref="syncPill" />
				</div>

				<template v-if="section === 'settings' && canAdmin">
					<!-- ══════════════ Settings ══════════════ -->
					<section class="flex flex-col gap-4">
						<div class="flex items-center justify-between gap-3">
							<div class="text-base font-semibold text-ink-gray-9">
								Behavioural learning
							</div>
							<Switch v-model="settings.pattern_learning_enabled" size="md" />
						</div>
						<div class="flex items-center justify-between gap-3">
							<div class="text-sm font-medium text-ink-gray-9">
								Auto-fill invoices and orders from past data
							</div>
							<Switch v-model="settings.pattern_autofill_enabled" size="md" />
						</div>
						<div class="grid grid-cols-1 gap-3 sm:grid-cols-3">
							<FormControl
								type="time"
								label="Run from"
								:modelValue="settings.pattern_window_start"
								@update:modelValue="(v) => (settings.pattern_window_start = v)"
							/>
							<FormControl
								type="time"
								label="Run until"
								:modelValue="settings.pattern_window_end"
								@update:modelValue="(v) => (settings.pattern_window_end = v)"
							/>
							<FormControl
								type="number"
								label="Max findings per run"
								:modelValue="settings.pattern_max_proposals_per_run"
								@update:modelValue="
									(v) => (settings.pattern_max_proposals_per_run = v)
								"
							/>
						</div>
						<div
							class="flex flex-wrap items-center justify-between gap-3 border-t pt-3"
						>
							<div class="flex flex-wrap items-center gap-x-2 gap-y-1 text-sm">
								<Badge
									variant="subtle"
									:theme="status.enabled ? 'green' : 'gray'"
									:label="status.enabled ? 'On' : 'Off'"
								/>
								<template v-if="status.lastRunAt">
									<span class="text-ink-gray-5">Last run</span>
									<Tooltip :text="exactDate(status.lastRunAt)">
										<span class="text-ink-gray-8">{{
											timeAgo(status.lastRunAt)
										}}</span>
									</Tooltip>
								</template>
								<template v-if="status.nextRunAt">
									<span class="text-ink-gray-4">·</span>
									<span class="text-ink-gray-5">Next</span>
									<Tooltip :text="exactDate(status.nextRunAt)">
										<span class="text-ink-gray-8">{{
											timeAgo(status.nextRunAt)
										}}</span>
									</Tooltip>
								</template>
							</div>
							<Button
								variant="solid"
								label="Save"
								:loading="savingSettings"
								@click="saveSettings"
							/>
						</div>
					</section>

					<!-- ══════════════ Learn from custom apps ══════════════ -->
					<AppLearningCard ref="appLearningCard" />
				</template>

				<!-- ══════════════ Past runs (from the right-end button) ══════════════ -->
				<section v-else-if="section === 'runs' && canAdmin" class="flex flex-col gap-3">
					<div class="text-base font-semibold text-ink-gray-9">Past runs</div>
					<div
						v-if="!runs.loading && !runs.rows.length"
						class="flex flex-col items-center gap-1 rounded-lg border border-dashed py-10 text-center"
					>
						<FeatherIcon name="activity" class="size-7.5 text-ink-gray-5" />
						<span class="text-lg font-medium text-ink-gray-8">No runs yet</span>
						<span class="text-p-base text-ink-gray-6"
							>Use "Run analysis now" to find habits in your past documents.</span
						>
					</div>
					<ListView
						v-else
						class="!w-full"
						:columns="RUN_COLUMNS"
						:rows="runs.rows"
						row-key="name"
						:options="{
							selectable: false,
							resizeColumn: false,
							showTooltip: true,
						}"
					>
						<template #default>
							<ListHeader>
								<ListHeaderItem v-for="c in RUN_COLUMNS" :key="c.key" :item="c" />
							</ListHeader>
							<ListRows />
						</template>
						<template #cell="{ column, row }">
							<div class="text-base">
								<Badge
									v-if="column.key === 'status'"
									variant="subtle"
									:theme="runStatusTheme(row.status)"
									:label="row.status || 'Unknown'"
								/>
								<span
									v-else-if="column.key === 'started_at'"
									class="text-ink-gray-7"
									:title="row.started_at ? exactDate(row.started_at) : ''"
									>{{ row.started_at ? timeAgo(row.started_at) : "" }}</span
								>
								<a
									v-else-if="column.key === 'details'"
									:href="deskUrl('Jarvis Pattern Run', row.name)"
									target="_blank"
									rel="noopener"
									class="text-ink-gray-6 hover:underline"
									>Details</a
								>
								<span v-else class="text-ink-gray-7">{{ row[column.key] }}</span>
							</div>
						</template>
					</ListView>
				</section>

				<SkillCandidates
					v-else-if="section === 'candidates'"
					ref="candidatesView"
					v-model:history="candidatesHistory"
					@count="onCandidateCount"
					@applied="syncPill && syncPill.checkNow && syncPill.checkNow()"
				/>

				<AutofillList v-else-if="section === 'autofill'" />
			</div>
		</div>

		<LearningGuide v-model="guideOpen" />
	</div>
</template>

<script setup>
// AnalysisTab - the pattern-learning settings + run telemetry, the "Analysis"
// tab inside the Skills page (Skills IA v2). Split out of the old LearningTab:
// this file owns the Settings card (enable / window / max proposals / Save),
// the Run-now control (top-right, confirm popup, dynamic first-run label) and
// a "Runs & findings" pane that renders the latest-run telemetry + detector
// coverage from get_learning_status. The decision queue lives in ReviewTab.
import { ref, reactive, computed, onMounted, watch } from "vue";
import {
	Badge,
	Breadcrumbs,
	Button,
	FeatherIcon,
	FormControl,
	Switch,
	Tooltip,
	ListView,
	ListHeader,
	ListHeaderItem,
	ListRows,
	toast,
	confirmDialog,
} from "frappe-ui";
import { useRouter } from "vue-router";
import LayoutHeader from "@/components/LayoutHeader.vue";
import AppLearningCard from "@/components/learning/AppLearningCard.vue";
import LearningGuide from "@/components/learning/LearningGuide.vue";
import SkillCandidates from "@/components/learning/SkillCandidates.vue";
import AutofillList from "@/components/learning/AutofillList.vue";
import SyncPill from "./SyncPill.vue";
import { timeAgo, exactDate } from "@/utils/datetime";
import {
	runPatternAnalysisNow,
	getLearningSettings,
	setLearningSettings,
	getLearningStatus,
	listLearningRuns,
} from "@/api/learning";
import { brand } from "@/branding";
import { errHtml } from "@/lib/errors";

const props = defineProps({
	canAdmin: { type: Boolean, default: true },
});
const emit = defineEmits(["changed"]);
const router = useRouter();

// ── state ────────────────────────────────────────────────────────────────────
// The sidebar badge links to "#analysis?section=candidates": open the pending
// skill candidates, not Settings, for an admin who clicks it.
const wantsCandidates = () =>
	/[?&]section=candidates\b/.test(router.currentRoute.value.hash || "");
const section = ref(props.canAdmin && !wantsCandidates() ? "settings" : "candidates");
// Clicking the badge while this tab is already open changes only the hash.
watch(
	() => router.currentRoute.value.hash,
	() => {
		if (wantsCandidates()) section.value = "candidates";
	}
);
const pendingCandidates = ref(0);
// A decided candidate changes the pending count; the sidebar badge keeps the old
// number until the parent re-reads it, so tell it.
function onCandidateCount(n) {
	const changed = n !== pendingCandidates.value;
	pendingCandidates.value = n;
	if (changed) emit("changed");
}
const candidatesHistory = ref(false);
const candidatesView = ref(null);
const syncPill = ref(null);
const savingSettings = ref(false);
const runningNow = ref(false);
// "How it works" guide + the on-demand "Past runs" list.
const guideOpen = ref(false);
const runsOpen = ref(false);
const RUN_COLUMNS = [
	{ label: "Status", key: "status", width: "9rem" },
	{ label: "Kind", key: "kind", width: "9rem" },
	{ label: "Trigger", key: "trigger", width: "8rem" },
	{ label: "Started", key: "started_at", width: "9rem" },
	{ label: "Found", key: "found", width: "6rem" },
	{ label: "New", key: "new", width: "6rem" },
	{ label: "Updated", key: "updated", width: "6rem" },
	{ label: "", key: "details", width: "1fr", align: "right" },
];
const runs = reactive({ rows: [], loading: false });
async function loadRuns() {
	runs.loading = true;
	try {
		runs.rows = ((await listLearningRuns(20)) || {}).runs || [];
	} catch (e) {
		toast.error(errHtml(e));
	} finally {
		runs.loading = false;
	}
}
function toggleRuns() {
	if (section.value === "runs") {
		section.value = "settings";
		return;
	}
	section.value = "runs";
	loadRuns();
}

const settings = reactive({
	pattern_learning_enabled: false,
	pattern_autofill_enabled: false,
	pattern_window_start: "",
	pattern_window_end: "",
	pattern_max_proposals_per_run: 10,
	pattern_row_budget_per_night: 500000,
});
const status = reactive({
	enabled: false,
	lastRunAt: "",
	lastRunStatus: "",
	nextRunAt: "",
	scanMode: "",
	latestRun: null,
});

// ── display helpers ──────────────────────────────────────────────────────────
function toHHMM(t) {
	const m = /^(\d{1,2}):(\d{2})/.exec(String(t || ""));
	return m ? `${m[1].padStart(2, "0")}:${m[2]}` : "";
}
// Coerce an Int field to a number, falling back to a default only for a truly
// absent value (null / undefined / ""); a legitimate 0 is kept.
function intOr(v, d) {
	if (v === null || v === undefined || v === "") return d;
	const n = Number(v);
	return Number.isFinite(n) ? n : d;
}
// Never let a valid submitted window round-trip to blank. A midnight Time (00:00)
// can serialize back as "" through a falsy timedelta server-side; when the echo
// is blank but we sent a real value, keep what we sent.
function keepTime(returned, submitted) {
	return toHHMM(returned) || toHHMM(submitted) || String(submitted || "");
}
function deskUrl(doctype, name) {
	if (!doctype || !name) return "";
	const dt = String(doctype).toLowerCase().replace(/ /g, "-");
	return `/app/${dt}/${encodeURIComponent(name)}`;
}
// Jarvis Pattern Run status → badge theme (Queued/Running/Paused/Completed/
// Partial/Failed per the doctype Select).
function runStatusTheme(s) {
	if (s === "Completed") return "green";
	if (s === "Failed") return "red";
	if (s === "Partial") return "orange";
	if (s === "Running") return "blue";
	return "gray";
}

// Coverage note is printed ONCE. The engine appends it to pattern_last_run_status
// (rendered as plain text in the settings pane), so suppress the standalone line
// when the summary already contains it, otherwise it prints twice.
const coverageNote = computed(() => {
	const note = (status.latestRun && status.latestRun.coverage_note) || "";
	if (!note) return "";
	return (status.lastRunStatus || "").includes(note) ? "" : note;
});

// ── loaders ──────────────────────────────────────────────────────────────────
async function loadStatus() {
	try {
		const st = await getLearningStatus();
		status.enabled = !!st.enabled;
		status.lastRunAt = st.last_run_at || "";
		status.lastRunStatus = st.last_run_status || "";
		status.nextRunAt = st.next_run_at || "";
		status.scanMode = st.scan_mode || "";
		status.latestRun = st.latest_run || null;
	} catch (e) {
		// parent mounts this only for SMs; a failure here means no access
		toast.error(errHtml(e));
	}
}

async function loadSettings() {
	try {
		const res = await getLearningSettings();
		const s = res.settings || {};
		settings.pattern_learning_enabled = !!s.pattern_learning_enabled;
		// Ships OFF: only an explicit 1 reads as on.
		settings.pattern_autofill_enabled = !!s.pattern_autofill_enabled;
		settings.pattern_window_start = toHHMM(s.pattern_window_start);
		settings.pattern_window_end = toHHMM(s.pattern_window_end);
		settings.pattern_max_proposals_per_run = intOr(s.pattern_max_proposals_per_run, 10);
		settings.pattern_row_budget_per_night = intOr(s.pattern_row_budget_per_night, 500000);
	} catch (e) {
		toast.error(errHtml(e));
	}
}

const appLearningCard = ref(null);

function reloadAll() {
	if (props.canAdmin) {
		loadStatus();
		loadSettings();
		// the header Refresh also refreshes the app-learning overview + run list
		if (appLearningCard.value) appLearningCard.value.reload();
		if (section.value === "runs") loadRuns();
	}
	if (candidatesView.value && candidatesView.value.reload) candidatesView.value.reload();
}

// Pointer card affordance only (DESIGN.md §6 ADOPTED: "Settings discoverability
// - gear on Personalise (admin-only) AND a link card on Analysis tab"). This
// deliberately just switches the Skills-page hash tab; it does NOT also open
// the Settings dialog itself - PersonaliseTab.vue owns that gear + its
// `settingsOpen` ref, and reaching into a sibling tab's local state from here
// would mean inventing a NEW cross-component channel for one convenience
// click (the brief explicitly says not to over-engineer this). The user sees
// the same admin-only gear on arrival and opens Settings from there.
function goPersonalise() {
	router.push({ hash: "#personalise" });
}

// ── settings actions ─────────────────────────────────────────────────────────
async function saveSettings() {
	savingSettings.value = true;
	try {
		const res = await setLearningSettings({
			pattern_learning_enabled: settings.pattern_learning_enabled ? 1 : 0,
			pattern_autofill_enabled: settings.pattern_autofill_enabled ? 1 : 0,
			pattern_window_start: settings.pattern_window_start,
			pattern_window_end: settings.pattern_window_end,
			pattern_max_proposals_per_run: Number(settings.pattern_max_proposals_per_run) || 0,
			pattern_row_budget_per_night: Number(settings.pattern_row_budget_per_night) || 0,
		});
		const s = (res && res.settings) || {};
		settings.pattern_window_start = keepTime(
			s.pattern_window_start,
			settings.pattern_window_start
		);
		settings.pattern_window_end = keepTime(s.pattern_window_end, settings.pattern_window_end);
		toast.success("Settings saved");
		loadStatus();
	} catch (e) {
		toast.error(errHtml(e));
	} finally {
		savingSettings.value = false;
	}
}

function runNow() {
	confirmDialog({
		title: "Run analysis now?",
		message:
			"Runs now instead of waiting for the nightly window. This can add load to your database. New findings become Personalise questions, and skill-shaped ones land pending in Skill candidates.",
		onConfirm: async ({ hideDialog }) => {
			runningNow.value = true;
			try {
				const r = await runPatternAnalysisNow();
				hideDialog();
				if (r && r.ok === false) {
					toast.error(r.reason || "Could not start the run.");
				} else {
					toast.success("Analysis started" + (r && r.run ? ` (${r.run})` : ""));
				}
				loadStatus();
				emit("changed");
			} catch (e) {
				toast.error(errHtml(e));
			} finally {
				runningNow.value = false;
			}
		},
	});
}

// ── init ─────────────────────────────────────────────────────────────────────
onMounted(async () => {
	if (!props.canAdmin) return;
	await loadStatus();
	loadSettings();
});
</script>
