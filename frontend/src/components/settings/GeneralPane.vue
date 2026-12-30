<template>
	<SettingsPane title="General" description="Chat behavior and notifications.">
		<!-- One spinner until the saved preferences have answered (ConnectorsPane's
		     markup). The body stays mounted underneath, hidden, so the switches paint
		     once with real values. A kept-alive refresh never shows it again. -->
		<div v-if="!firstLoaded" class="grid place-items-center py-10">
			<JvSpinner />
		</div>
		<div v-show="firstLoaded">
			<h3 class="text-base font-semibold text-ink-gray-9">Behavior</h3>
			<div class="mt-2">
				<ToggleRow
					title="Show tool activity"
					help="Show the tools each reply used, with their inputs and outputs."
					:modelValue="showActivityDetail"
					@update:modelValue="setActivityDetail"
				/>
				<ToggleRow
					:title="AUTO_MODE_COPY.settingsTitle"
					:help="AUTO_MODE_COPY.settingsHelp"
					:modelValue="defaultAutoMode"
					@update:modelValue="setDefaultAutoMode"
				/>
				<ToggleRow
					title="Notify when a reply is ready"
					:help="`Browser notification when ${brand.agentName} finishes while you are in another tab.`"
					:modelValue="notifyEnabled"
					:disabled="!notifySupported"
					@update:modelValue="onToggleNotify"
				/>
				<!-- The store gates notifyEnabled on Notification.permission as well as
				     the stored preference, so this switch can read off while the server
				     row says on. Without a line here that looks like a broken toggle. -->
				<p v-if="!notifySupported" class="pb-2 text-p-sm text-ink-gray-5">
					This browser does not support notifications.
				</p>
				<p v-else-if="notifyBlocked" class="pb-2 text-p-sm text-ink-gray-5">
					Notifications are blocked for this site. Allow them in your browser settings to
					turn this on.
				</p>
				<ToggleRow
					title="Show holiday touches"
					help="Holiday and birthday greetings on the welcome screen."
					:modelValue="showHolidayTouches"
					:disabled="!holidayTouchesLoaded || holidayTouchesSaving"
					@update:modelValue="onToggleHolidayTouches"
				/>
				<ToggleRow
					title="Suggest follow-up replies"
					:help="`A few likely next messages under ${brand.agentName}'s latest reply. Tap one to send it.`"
					:modelValue="suggestReplies"
					:disabled="!suggestRepliesLoaded || suggestRepliesSaving"
					@update:modelValue="onToggleSuggestReplies"
				/>
			</div>

			<template v-if="approvalNotices">
				<hr class="my-8" />

				<h3 class="text-base font-semibold text-ink-gray-9">Approval notifications</h3>
				<p class="mt-1 text-p-sm text-ink-gray-6">
					Choose what the bell tells you about. You can still open and answer the rest.
				</p>
				<!-- Not shown as switches until the saved values are known: they would
				     read "on" for someone who turned them off. -->
				<div
					v-if="!noticePrefsLoaded"
					role="status"
					class="mt-3 flex items-center gap-3 text-p-sm text-ink-gray-6"
				>
					<template v-if="noticePrefsFailed">
						<span>Your choices could not be loaded.</span>
						<Button
							variant="subtle"
							size="sm"
							label="Retry"
							:loading="noticePrefsRetrying"
							@click="retryNoticePrefs"
						/>
					</template>
					<JvSpinner v-else />
				</div>
				<div v-else class="mt-2">
					<ToggleRow
						v-for="n in NOTICE_GROUPS"
						:key="n.field"
						:title="n.title"
						:help="n.help"
						:modelValue="noticePrefs[n.field]"
						:disabled="!!noticeSaving"
						@update:modelValue="(v) => onToggleNotice(n.field, v)"
					/>
				</div>
			</template>

			<!-- Shows itself, rule included, only for a user with a linked number. -->
			<MyWhatsApp />

			<hr class="my-8" />

			<template v-if="isSM">
				<h3 class="text-base font-semibold text-ink-gray-9">Troubleshooting</h3>
				<div
					class="mt-2 flex flex-col gap-2 sm:flex-row sm:items-start sm:justify-between sm:gap-4"
				>
					<div class="flex min-w-0 flex-1 flex-col gap-0.5">
						<span class="text-base font-medium text-ink-gray-8">Reset workspace</span>
						<span class="max-w-lg text-p-sm text-ink-gray-6">
							Deletes this workspace's container and creates a new one with the same
							settings, then reconnects automatically. Use it when chat is stuck or
							does not connect. Chat stops for everyone in this workspace while it
							runs, usually a few minutes. Chats, skills, macros and AI models are
							kept, because they are stored on your site, not in the container. The
							subscription is also kept. Saved Payment Calendar views are reset.
						</span>
					</div>
					<Button
						v-if="!resetting && !resetOpen"
						class="shrink-0 self-start"
						variant="subtle"
						theme="gray"
						label="Reset workspace"
						@click="openReset"
					/>
				</div>

				<div v-if="resetting" class="mt-3">
					<Badge :label="resetStatusLabel" theme="blue" variant="subtle" />
					<p class="mt-2 text-p-sm text-ink-gray-6">{{ resetNote }}</p>
				</div>

				<div v-else-if="resetOpen" class="mt-3 max-w-lg">
					<!-- Omit data options here. Keep wipe_data and revoke_llm for the CLI and support API only. -->
					<textarea
						v-model="resetReason"
						rows="2"
						class="w-full rounded-md border bg-surface-white p-2 text-p-sm text-ink-gray-8"
						placeholder="What's wrong? (optional)"
					/>
					<div ref="resetFormEl" class="mt-4 flex items-center gap-2">
						<Button
							variant="subtle"
							theme="gray"
							label="Reset workspace"
							iconLeft="refresh-cw"
							:loading="resetBusy"
							@click="doReset"
						/>
						<Button
							variant="ghost"
							label="Cancel"
							:disabled="resetBusy"
							@click="closeReset"
						/>
					</div>
				</div>

				<hr class="my-8" />
			</template>

			<!-- Use red subtle buttons here. Use solid red only in the confirmation dialog (design.md §4.1). -->
			<h3 class="text-base font-semibold text-ink-gray-9">Danger zone</h3>
			<div
				class="mt-2 flex flex-col gap-2 sm:flex-row sm:items-start sm:justify-between sm:gap-4"
			>
				<div class="flex min-w-0 flex-1 flex-col gap-0.5">
					<span class="text-base font-medium text-ink-gray-8">Delete my chats</span>
					<span class="max-w-lg text-p-sm text-ink-gray-6">
						Permanently delete your chats and all their messages, including chats that
						Jarvis started for you. Chats that belong to other people are not affected.
						People you shared a deleted chat with lose access to it. Chats with a reply
						in progress, an active physical count plan, or recorded counts are kept.
						Macros and skills stay.
					</span>
				</div>
				<Button
					class="shrink-0 self-start"
					variant="subtle"
					theme="red"
					label="Delete my chats"
					:loading="clearing"
					@click="onClearAllHistory"
				/>
			</div>

			<div
				v-if="isSystemManager"
				class="mt-6 flex flex-col gap-2 sm:flex-row sm:items-start sm:justify-between sm:gap-4"
			>
				<div class="flex min-w-0 flex-1 flex-col gap-0.5">
					<span class="text-base font-medium text-ink-gray-8">
						Erase workspace and start over
					</span>
					<span class="max-w-lg text-p-sm text-ink-gray-6">{{
						eraseWorkspaceDescription
					}}</span>
				</div>
				<Button
					class="shrink-0 self-start"
					variant="subtle"
					theme="red"
					label="Erase and start over"
					:loading="onboardingResetBusy"
					@click="doResetOnboarding"
				/>
			</div>
		</div>
	</SettingsPane>
</template>

<script setup>
import { ref, computed, nextTick, onMounted, onBeforeUnmount } from "vue";
import { Badge, Button, toast } from "frappe-ui";
import { useShellStore } from "@/stores/shell";
import { useConfirm } from "@/composables/useConfirm";
import { useKeptAlive } from "@/composables/useKeptAlive";
import { useAutoModeConsent } from "@/composables/useAutoModeConsent";
import { AUTO_MODE_COPY } from "@/lib/autoMode";
import SettingsPane from "@/components/settings/SettingsPane.vue";
import MyWhatsApp from "@/components/settings/MyWhatsApp.vue";
import ToggleRow from "@/components/settings/ToggleRow.vue";
import JvSpinner from "@/components/JvSpinner.vue";
import { brand } from "@/branding";
import { holidayTouch } from "@/holidayTouch";
import { suggestRepliesOn } from "@/lib/suggestRepliesPref";
import * as api from "@/api";
import { errHtml, escapeHtml } from "@/lib/errors";
import { causeOf, nextStepOf } from "@/lib/chatErrorCopy";
import {
	CLEAR_HISTORY_CONFIRM,
	clearHistoryFailedNotice,
	clearHistoryOutcome,
} from "@/lib/clearHistory";
import { noticesOn } from "@/notify/notices";

const store = useShellStore();
const { confirm } = useConfirm();

// Same tier as the server's require_jarvis_admin: shows Troubleshooting.
const isSM = !!(window.is_system_manager || window.is_jarvis_admin);
// dev.reset_onboarding uses only_for("System Manager"). The server returns 403
// to a Jarvis Admin without that role.
const isSystemManager = !!window.is_system_manager;

// Personal switch for the holiday touches (worn item, greeting, advance wish). The
// server row is the truth (default on); the row stays disabled until it has answered
// (so it never shows "on" for a user who turned it off) and while a save is running.
const showHolidayTouches = ref(true);
const holidayTouchesLoaded = ref(false);
const holidayTouchesSaving = ref(false);
// Personal switch for suggested follow-up replies, the same way: the server row is the
// truth (default on); disabled until it answered and while a save runs.
const suggestReplies = ref(true);
const suggestRepliesLoaded = ref(false);
const suggestRepliesSaving = ref(false);
// Which Approval Board items reach the bell (#3226). Off a group, the board is unchanged.
const approvalNotices = noticesOn();
const NOTICE_GROUPS = [
	{
		field: "notify_my_chats",
		title: "My chats",
		help: "Questions and confirmations from your own chats.",
	},
	{
		field: "notify_my_documents",
		title: "My documents",
		help: "Files you added, or that came in through an upload rule you own.",
	},
	{
		field: "notify_reviews",
		title: "Reviews assigned to me",
		help: "Items where someone named you as a reviewer.",
	},
	{
		field: "notify_manager_items",
		title: "Items I can answer as a manager",
		help: "Other people's items that your role lets you answer.",
	},
];
const noticePrefs = ref(Object.fromEntries(NOTICE_GROUPS.map((n) => [n.field, true])));
const noticePrefsLoaded = ref(false);
const noticePrefsFailed = ref(false);
const noticePrefsRetrying = ref(false);
const noticeSaving = ref("");

async function loadSettings() {
	// Roam notify/activity-detail prefs from the server row, falling back to the
	// localStorage cache the store already booted from on any failure (endpoint
	// not deployed yet, network error) — never blocks or errors the pane.
	try {
		const res = await api.getMySettings();
		if (!res || res.ok === false || !res.data) return false;
		store.syncSettingsFromServer(res.data);
		if (res.data.show_holiday_touches !== undefined) {
			showHolidayTouches.value = !!res.data.show_holiday_touches;
			holidayTouch.setShown(showHolidayTouches.value);
		}
		if (res.data.suggest_replies !== undefined) {
			suggestReplies.value = !!res.data.suggest_replies;
			suggestRepliesOn.value = suggestReplies.value;
		}
		for (const { field } of NOTICE_GROUPS)
			if (res.data[field] !== undefined) noticePrefs.value[field] = !!res.data[field];
		noticePrefsLoaded.value = true;
		return true;
	} catch (e) {
		/* prefs stay on the localStorage cache */
		return false;
	} finally {
		// Settled, one way or the other: the holiday and suggestion switches can be used now.
		holidayTouchesLoaded.value = true;
		suggestRepliesLoaded.value = true;
		// A failed refresh keeps the values already on screen.
		noticePrefsFailed.value = !noticePrefsLoaded.value;
	}
}
async function retryNoticePrefs() {
	noticePrefsRetrying.value = true;
	await loadSettings();
	noticePrefsRetrying.value = false;
}
// SettingsDialog keeps this pane alive, so useKeptAlive owns the mount load and
// the refresh on re-activation. loadSettings swallows its own failure, so the
// first load always settles; firstLoaded is never reset, so a refresh swaps
// values in place without the spinner.
const firstLoaded = ref(false);
// The longest the pane waits before it shows anyway (the AI models pane uses the
// same 12 s cap): a stalled call must not hold the Danger zone behind the spinner.
const FIRST_PAINT_MAX_MS = 12000;
let firstPaintTimer = null;
useKeptAlive(async () => {
	if (!firstLoaded.value && !firstPaintTimer) {
		firstPaintTimer = setTimeout(() => (firstLoaded.value = true), FIRST_PAINT_MAX_MS);
	}
	const ok = await loadSettings();
	clearTimeout(firstPaintTimer);
	firstLoaded.value = true;
	return ok;
});
onBeforeUnmount(() => clearTimeout(firstPaintTimer));

// Device-local prefs live in the shell store (single source of truth) so that
// toggling here also updates ChatView's live gating same-tab. Read + delegate.
const showActivityDetail = computed(() => store.activityDetail);
function setActivityDetail(v) {
	store.setActivityDetail(v);
}
// Per-chat auto mode default (#581). Turning it on while the first-time warning
// has not been acknowledged opens the shared confirm first; Cancel leaves it off
// (the Switch is controlled, so not writing the store leaves it showing off).
// Turning it off never asks.
const { ensureAutoModeConsent } = useAutoModeConsent();
const defaultAutoMode = computed(() => !!store.defaultAutoMode);
async function setDefaultAutoMode(v) {
	// save: false - the server records the acknowledgement with the default, so this
	// stays one request (two saves of the settings row in a row can collide).
	if (v && !(await ensureAutoModeConsent({ save: false }))) return;
	store.setDefaultAutoMode(v);
}
const notifyEnabled = computed(() => store.notifyEnabled);
// Notification.permission is not reactive, so snapshot it on mount and again
// after each toggle attempt (the store may prompt, and the answer changes it).
const notifySupported = typeof Notification !== "undefined";
const notifyPermission = ref(notifySupported ? Notification.permission : "unsupported");
const notifyBlocked = computed(() => notifyPermission.value === "denied");
async function onToggleNotify() {
	await store.toggleNotify();
	if (notifySupported) notifyPermission.value = Notification.permission;
}

// The page's own answer follows the saved preference, so turning it on never refetches
// before the preference is stored.
async function onToggleHolidayTouches(value) {
	if (holidayTouchesSaving.value) return;
	const previous = showHolidayTouches.value;
	showHolidayTouches.value = !!value;
	holidayTouchesSaving.value = true;
	try {
		await api.updateMySettings({ show_holiday_touches: value ? 1 : 0 });
		holidayTouch.setShown(value);
	} catch (e) {
		showHolidayTouches.value = previous;
		toast.error(errHtml(e, "The holiday setting was not saved."));
	} finally {
		holidayTouchesSaving.value = false;
	}
}

async function onToggleNotice(field, value) {
	if (noticeSaving.value) return;
	const previous = noticePrefs.value[field];
	noticePrefs.value[field] = !!value;
	noticeSaving.value = field;
	try {
		await api.updateMySettings({ [field]: value ? 1 : 0 });
	} catch (e) {
		noticePrefs.value[field] = previous;
		toast.error(errHtml(e));
	} finally {
		noticeSaving.value = "";
	}
}

async function onToggleSuggestReplies(value) {
	if (suggestRepliesSaving.value) return;
	const previous = suggestReplies.value;
	suggestReplies.value = !!value;
	suggestRepliesSaving.value = true;
	try {
		await api.updateMySettings({ suggest_replies: value ? 1 : 0 });
		suggestRepliesOn.value = !!value;
	} catch (e) {
		suggestReplies.value = previous;
		toast.error(errHtml(e, "The suggested replies setting was not saved."));
	} finally {
		suggestRepliesSaving.value = false;
	}
}

// On a chat route ChatView registers its own action, which also resets the open
// chat. On any other route there is no open chat, so this pane asks and deletes.
const clearing = ref(false);
async function onClearAllHistory() {
	if (clearing.value) return;
	clearing.value = true;
	try {
		await (store.settingsActions.clearAllHistory || deleteMyChats)();
	} finally {
		clearing.value = false;
	}
}

async function deleteMyChats() {
	const ok = await confirm({
		title: "Delete your chats?",
		message: CLEAR_HISTORY_CONFIRM,
		confirmLabel: "Delete my chats",
		danger: true,
	});
	if (!ok) return;
	try {
		const { notice, failed } = clearHistoryOutcome(await api.clearChatHistory(), "");
		if (!notice) toast.success("Your chats were deleted.");
		else toast[failed ? "error" : "info"](escapeHtml(notice), { duration: 9 });
	} catch (e) {
		// The server deletes chat by chat, so some may be gone although this failed.
		const what = clearHistoryFailedNotice(causeOf(e) || "Couldn't delete your chats");
		toast.error(escapeHtml([what, nextStepOf(e)].filter(Boolean).join(" ")), {
			duration: 9,
		});
	}
	store.loadConversations();
}

// -- Reset workspace (Troubleshooting) -------------------------------------
const resetOpen = ref(false);
const resetReason = ref("");
const resetBusy = ref(false);
const resetting = ref(false);
const resetState = ref({});

// Poll every 3s while resetting, up to 15 min; the tenant-side */5 cron backstop
// converges a closed tab, so timing out here just stops the spinner.
const POLL_MS = 3000;
const POLL_BUDGET_MS = 15 * 60 * 1000;
let pollTimer = null;
let pollStarted = 0;

const resetStatusLabel = computed(() =>
	resetState.value.status === "Pending Capacity"
		? "Waiting for capacity…"
		: "Rebuilding your workspace…"
);
const resetNote = computed(() => {
	if (resetState.value.message) return resetState.value.message;
	return "This usually takes a few minutes. You can leave this page open. Chat reloads when the workspace is back.";
});

const resetFormEl = ref(null);

function openReset() {
	resetOpen.value = true;
	nextTick(() => resetFormEl.value?.scrollIntoView({ behavior: "smooth", block: "nearest" }));
}

function closeReset() {
	resetOpen.value = false;
	resetReason.value = "";
}

async function doReset() {
	const ok = await confirm({
		title: "Reset workspace?",
		message:
			"This deletes the workspace's container and creates a new one with the same settings. Chat stops for everyone in this workspace until it reconnects, usually in a few minutes. Chats, skills, macros and AI models are kept. Saved Payment Calendar views are reset. If chat asks you to sign in to your AI account again, open Settings > AI models.",
		confirmLabel: "Reset workspace",
		danger: false,
	});
	if (!ok) return;
	resetBusy.value = true;
	try {
		const out = (await api.requestWorkspaceReset(resetReason.value)) || {};
		closeReset();
		resetState.value = out;
		resetting.value = true;
		toast.success("Resetting your workspace.");
		startPoll();
	} catch (e) {
		toast.error(errHtml(e, "Could not reset the workspace."));
	} finally {
		resetBusy.value = false;
	}
}

const eraseWorkspaceDescription =
	"Permanently delete this workspace's content for every user: chats, skills, macros, triggers, approvals, learned patterns, My Preferences, wiki pages and dashboards. Saved Payment Calendar views are reset. This also removes the connection and AI setup, then opens the setup wizard. Uploaded files and the subscription are kept. This cannot be undone.";
const onboardingResetBusy = ref(false);

// Erase and start over uses the same full wipe as the reset-onboarding CLI.
// It completes synchronously, then reloads the app into the setup wizard.
async function doResetOnboarding() {
	const ok = await confirm({
		title: "Erase the workspace for all users?",
		message: eraseWorkspaceDescription,
		confirmLabel: "Erase and start over",
		danger: true,
	});
	if (!ok) return;
	onboardingResetBusy.value = true;
	try {
		await api.resetOnboarding(true);
		toast.success("Workspace content erased. Starting setup.");
		setTimeout(() => window.location.assign("/jarvis/onboarding"), 600);
	} catch (e) {
		toast.error(errHtml(e, "Could not erase the workspace."));
		onboardingResetBusy.value = false;
	}
}

// Poll only during a reset, even when a tab switch hides this pane.
// When the workspace is back, reload from any tab. A full reload drops the memoized readiness verdict.
function startPoll() {
	stopPoll();
	pollStarted = Date.now();
	pollTimer = setInterval(pollReset, POLL_MS);
}

function stopPoll() {
	if (pollTimer) clearInterval(pollTimer);
	pollTimer = null;
}

async function pollReset() {
	if (Date.now() - pollStarted > POLL_BUDGET_MS) {
		stopPoll();
		resetting.value = false;
		toast.error(
			resetState.value.status === "Pending Capacity"
				? "No new server is free yet, so the reset waits. Check back in a few minutes."
				: "The new workspace is taking longer than usual to start. Reload the page in a few minutes."
		);
		return;
	}
	let s;
	try {
		s = (await api.workspaceResetState()) || {};
	} catch (e) {
		return; // transient — the container is mid-rebuild; keep polling
	}
	resetState.value = s;
	if (s.ready) {
		stopPoll();
		toast.success("Workspace is back. Reloading.");
		setTimeout(() => window.location.assign("/jarvis/"), 800);
	}
}

async function resumeResetIfInFlight() {
	if (!isSM) return;
	try {
		const s = (await api.workspaceResetState()) || {};
		if (s.resetting && !s.ready) {
			resetState.value = s;
			resetting.value = true;
			startPoll();
		}
	} catch (e) {
		/* no in-flight reset to resume */
	}
}

onMounted(resumeResetIfInFlight);
onBeforeUnmount(stopPoll);
</script>
