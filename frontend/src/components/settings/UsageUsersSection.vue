<template>
	<div class="flex min-w-0 flex-col gap-3" data-testid="users-usage-section">
		<div
			v-if="loadError"
			class="flex flex-col items-center gap-3 rounded-lg border border-outline-gray-1 bg-surface-gray-1 py-10 text-center"
		>
			<FeatherIcon name="alert-triangle" class="size-8 text-ink-gray-4" />
			<span class="text-base text-ink-gray-6">{{ loadError }}</span>
			<Button
				variant="subtle"
				label="Retry"
				iconLeft="refresh-cw"
				:loading="loading"
				@click="loadUsers"
			/>
		</div>

		<div v-else-if="loading && !users.length" class="grid place-items-center py-10">
			<JvSpinner />
		</div>

		<div
			v-else-if="!users.length"
			class="flex flex-col items-center gap-2 rounded-lg border border-outline-gray-1 bg-surface-gray-1 py-10 text-center"
		>
			<FeatherIcon name="users" class="size-8 text-ink-gray-4" />
			<span class="text-base text-ink-gray-6">No users with settings or usage yet.</span>
		</div>

		<template v-else>
			<div class="flex flex-wrap items-center justify-between gap-2">
				<span class="text-xs text-ink-gray-6 tabular-nums">
					{{ users.length }} {{ users.length === 1 ? "user" : "users" }}
					<template v-if="cappedCount > 0"> · {{ cappedCount }} capped</template>
					· Open a user for the full usage report
				</span>
				<div class="flex flex-wrap items-center gap-2">
					<FormControl
						v-if="users.length > 5"
						type="text"
						class="w-64 max-w-full"
						placeholder="Search users"
						aria-label="Search users"
						:modelValue="search"
						@update:modelValue="(v) => (search = v)"
					>
						<template #prefix>
							<FeatherIcon name="search" class="size-4 text-ink-gray-5" />
						</template>
						<template v-if="search" #suffix>
							<button
								type="button"
								aria-label="Clear search"
								class="flex items-center text-ink-gray-4 hover:text-ink-gray-7"
								@click="search = ''"
							>
								<FeatherIcon name="x" class="size-3.5" />
							</button>
						</template>
					</FormControl>
					<Button
						v-if="showSyncAction"
						variant="subtle"
						size="sm"
						iconLeft="refresh-cw"
						:label="syncing ? 'Syncing…' : 'Sync from agent'"
						:loading="syncing"
						@click="onSync"
					/>
				</div>
			</div>

			<div
				v-if="!filteredUsers.length"
				class="rounded-lg border border-outline-gray-1 bg-surface-gray-1 py-6 text-center text-xs text-ink-gray-6"
			>
				No users match "{{ search }}".
			</div>

			<ListView
				v-else
				class="!w-full lg:!min-w-[41rem]"
				:columns="COLUMNS"
				:rows="rows"
				row-key="user"
				:options="LIST_OPTIONS"
			>
				<ListHeader class="max-lg:hidden" />
				<PlainRows stacked />
				<template #cell="{ column, row }">
					<!-- Focus rings are inset: list cells clip what sticks out. -->
					<button
						v-if="column.key === 'user'"
						type="button"
						class="block w-full min-w-0 rounded text-left focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-outline-gray-4"
						:aria-label="`Open usage report for ${nameOf(row.u)}`"
						@click="openReport(row.u)"
					>
						<div class="truncate text-sm font-medium text-ink-gray-9 hover:underline">
							{{ nameOf(row.u) }}
						</div>
						<div class="truncate text-xs text-ink-gray-5">{{ row.u.user }}</div>
					</button>

					<div v-else-if="column.key === 'spent'" class="min-w-0 tabular-nums">
						<template v-if="row.u.monthly_token_limit > 0">
							<UsageLimitBar
								:used-pct="rawPct(row.u)"
								:aria-label="`${nameOf(row.u)} token usage`"
							/>
							<div class="mt-1 flex items-center gap-x-2 text-xs text-ink-gray-6">
								<span class="truncate">
									{{ fmtTokens(limitWindow(row.u).used) }} of
									{{ fmtTokens(row.u.monthly_token_limit) }}
									{{ limitWindow(row.u).label
									}}<template v-if="!limitStatus(row.u)">
										· {{ pct(row.u) }}%</template
									>
								</span>
								<Badge
									v-if="limitStatus(row.u)"
									class="shrink-0"
									theme="red"
									variant="subtle"
									size="sm"
									:label="limitStatus(row.u)"
								/>
							</div>
							<div
								v-if="allTimeText(row.u)"
								class="mt-0.5 truncate text-xs text-ink-gray-5"
							>
								{{ allTimeText(row.u) }}
							</div>
						</template>
						<div v-else class="truncate text-xs text-ink-gray-6">
							{{ uncappedText(row.u) }}
						</div>
					</div>

					<div v-else-if="column.key === 'cap'" class="flex items-center gap-0.5">
						<span class="mr-1 truncate text-sm text-ink-gray-8">{{
							limitText(row.u)
						}}</span>
						<Button
							variant="ghost"
							size="sm"
							icon="edit-2"
							:tooltip="`Edit token limit for ${nameOf(row.u)}`"
							:label="`Edit token limit for ${nameOf(row.u)}`"
							@click="openEditor(row.u)"
						/>
						<Button
							variant="ghost"
							size="sm"
							icon="rotate-ccw"
							:tooltip="`Reset token counters for ${nameOf(row.u)}`"
							:label="`Reset tokens for ${nameOf(row.u)}`"
							:loading="resettingUser === row.u.user"
							:disabled="resettingUser === row.u.user"
							@click="onResetTokens(row.u)"
						/>
					</div>

					<div v-else class="truncate text-xs text-ink-gray-5">
						<span class="lg:hidden">Last activity </span
						>{{ row.u.last_usage_at ? timeAgo(row.u.last_usage_at) : "-" }}
					</div>
				</template>
			</ListView>
		</template>

		<UserUsageReportDialog
			v-if="reportUser"
			ref="reportDialogRef"
			v-model="reportOpen"
			:user="reportUser"
			:disable-outside-click-to-close="editorOpen || confirmOpen"
			:resetting="resettingUser === reportUser.user"
			@edit-limit="openEditor"
			@reset-tokens="onResetTokens"
		/>

		<TokenLimitDialog
			v-if="editor"
			v-model="editorOpen"
			:user="editor.user.user"
			:user-label="editor.user.full_name || editor.user.user"
			:model="editor.model ? editor.model.model : ''"
			:limit="Number((editor.model || editor.user).monthly_token_limit || 0)"
			:period="editor.user.limit_period || 'All time'"
			@saved="applySaved"
			@after-leave="onEditorClosed"
		/>
	</div>
</template>

<script setup>
import { computed, onMounted, ref } from "vue";
import { Badge, Button, FeatherIcon, FormControl, ListHeader, ListView, toast } from "frappe-ui";
import { timeAgo } from "@/utils/datetime";
import { allTimeText, fmtTokens, limitWindow } from "@/lib/tokens.js";
import JvSpinner from "@/components/JvSpinner.vue";
import PlainRows from "@/components/list/PlainRows.vue";
import UsageLimitBar from "@/components/settings/UsageLimitBar.vue";
import TokenLimitDialog from "@/components/settings/TokenLimitDialog.vue";
import UserUsageReportDialog from "@/components/settings/UserUsageReportDialog.vue";
import * as api from "@/api";
import { errHtml, errMessage as errMsg, escapeHtml } from "@/lib/errors";
import { confirm, confirmState } from "@/composables/useConfirm";

defineProps({
	showSyncAction: { type: Boolean, default: false },
});
const emit = defineEmits(["sync-error"]);

// ListView grows to its longest text by default. The classes on it make it fill the page
// instead, and scroll sideways only below the sum of these minimum widths. Without room for
// them (below 1024px) the rows are stacked.
const COLUMNS = [
	{ label: "User", key: "user", width: "minmax(8rem, 1.2fr)" },
	{ label: "Tokens spent", key: "spent", width: "minmax(13.5rem, 1.8fr)" },
	{ label: "Token cap", key: "cap", width: "minmax(10rem, 1fr)" },
	{ label: "Last activity", key: "last", width: "minmax(5.5rem, 0.6fr)" },
];
const LIST_OPTIONS = { selectable: false, showTooltip: false, rowHeight: 56 };

const users = ref([]);
const loading = ref(false);
const loadError = ref("");
const search = ref("");
const syncing = ref(false);

const cappedCount = computed(
	() => users.value.filter((u) => Number(u.monthly_token_limit || 0) > 0).length
);

const filteredUsers = computed(() => {
	const q = search.value.trim().toLowerCase();
	if (!q) return users.value;
	return users.value.filter(
		(u) =>
			String(u.full_name || "")
				.toLowerCase()
				.includes(q) ||
			String(u.user || "")
				.toLowerCase()
				.includes(q)
	);
});

const rows = computed(() => filteredUsers.value.map((u) => ({ user: u.user, u })));

function nameOf(u) {
	return u.full_name || u.user;
}

let loadUsersReqId = 0;
async function loadUsers() {
	if (typeof api.adminListUserUsage !== "function") return true;
	const reqId = ++loadUsersReqId;
	loading.value = true;
	loadError.value = "";
	try {
		const res = await api.adminListUserUsage();
		if (reqId !== loadUsersReqId) return true; // A newer request is on its way.
		if (res && res.ok === false) {
			loadError.value = "Usage did not load. Reload the page, then try again.";
			return false;
		}
		const rows = (res && res.data) || [];
		users.value = rows.map((u) => ({ ...u, per_model: u.per_model || [] }));
		return true;
	} catch (e) {
		if (reqId !== loadUsersReqId) return true;
		loadError.value = errMsg(e, "Usage did not load.");
		return false;
	} finally {
		if (reqId === loadUsersReqId) loading.value = false;
	}
}

function rawPct(u) {
	if (!u || !u.monthly_token_limit) return 0;
	return (limitWindow(u).used / Number(u.monthly_token_limit)) * 100;
}
function pct(u) {
	return Math.min(100, Math.round(rawPct(u)));
}
function limitStatus(u) {
	if (!u || !u.monthly_token_limit) return "";
	const used = limitWindow(u).used;
	const cap = Number(u.monthly_token_limit);
	if (used > cap) return "Over limit";
	if (used === cap) return "Limit reached";
	return "";
}
function uncappedText(u) {
	const month = u.month_tokens == null ? "" : `${fmtTokens(u.month_tokens)} this month · `;
	return `${month}${fmtTokens(u.total_tokens)} total · unlimited`;
}
function limitText(u) {
	if (!u.monthly_token_limit) return "Unlimited";
	return `${fmtTokens(u.monthly_token_limit)} · ${(u.limit_period || "All time").toLowerCase()}`;
}

const reportUser = ref(null);
const reportOpen = ref(false);
const reportDialogRef = ref(null);
function openReport(u) {
	reportUser.value = u;
	reportOpen.value = true;
}

const editor = ref(null);
const editorOpen = ref(false);
function openEditor(u, m = null) {
	editor.value = { user: u, model: m };
	editorOpen.value = true;
}
function onEditorClosed() {
	if (!editorOpen.value) editor.value = null;
}
function applySaved({ model, monthly_token_limit, limit_period }) {
	const { user: u, model: m } = editor.value;
	if (model && m) {
		m.monthly_token_limit = monthly_token_limit;
		if (reportOpen.value && reportDialogRef.value) reportDialogRef.value.loadReport();
		return;
	}
	if (limit_period !== (u.limit_period || "All time")) u.period_tokens = 0;
	u.monthly_token_limit = monthly_token_limit;
	u.limit_period = limit_period;
	if (reportOpen.value && reportDialogRef.value) reportDialogRef.value.loadReport();
}

const confirmOpen = computed(() => Boolean(confirmState.value));
const resettingUser = ref("");
function resetMessage(u) {
	const what = `Reset ${nameOf(
		u
	)}'s token counters for this month and the current limit period to 0? The all-time total and the usage history stay.`;
	const isAllTimeCap =
		Number(u.monthly_token_limit || 0) > 0 && (u.limit_period || "All time") === "All time";
	return isAllTimeCap ? `${what} Their all-time cap starts counting again from now.` : what;
}
async function onResetTokens(u) {
	if (!u || !u.user || resettingUser.value) return;
	const ok = await confirm({
		title: `Reset tokens · ${nameOf(u)}`,
		message: resetMessage(u),
		confirmLabel: "Reset tokens",
		danger: true,
	});
	if (!ok) return;
	resettingUser.value = u.user;
	try {
		const res = await api.adminResetUserTokens(u.user);
		if (res && res.ok === false) {
			toast.error(res.reason || "Could not reset tokens.");
			return;
		}
		u.period_tokens = 0;
		u.month_tokens = 0;
		// The server's figures: this user may have sent something since the list was read.
		const { total_tokens, total_tokens_at_reset } = (res && res.data) || {};
		if (total_tokens != null) u.total_tokens = total_tokens;
		if (total_tokens_at_reset != null) u.total_tokens_at_reset = total_tokens_at_reset;
		for (const m of u.per_model || []) {
			m.month_tokens = 0;
			m.month_input_tokens = 0;
			m.month_output_tokens = 0;
		}
		if (reportOpen.value && reportDialogRef.value) reportDialogRef.value.loadReport();
		toast.success("Tokens reset");
	} catch (e) {
		toast.error(errHtml(e));
	} finally {
		resettingUser.value = "";
	}
}

// What the server's `reason` means for the person pressing Sync.
const SYNC_REFUSALS = {
	agent_not_set:
		"Usage figures were not updated. This workspace has no assistant connected yet. Finish setup, then try again.",
	sync_failed:
		"Usage figures were not updated. An error stopped the update. Try again. If it fails again, report the problem to support.",
	gateway_unreachable:
		"Usage figures were not updated. The assistant could not be reached. Wait a minute, then try again.",
};

async function onSync() {
	syncing.value = true;
	emit("sync-error", "");
	try {
		const res = await api.adminSyncUsage();
		if (res && res.ok === false) {
			const msg =
				(Object.hasOwn(SYNC_REFUSALS, res.reason) && SYNC_REFUSALS[res.reason]) ||
				res.reason ||
				"Usage figures were not updated. Wait a minute, then try again.";
			emit("sync-error", msg);
			// The pane shows `msg` as text; the toast renders HTML.
			toast.error(escapeHtml(msg));
			return;
		}
		const d = (res && res.data) || {};
		toast.success(
			`Synced ${d.synced_sessions ?? 0} session${d.synced_sessions === 1 ? "" : "s"}, ${
				d.users_updated ?? 0
			} user${d.users_updated === 1 ? "" : "s"} updated`
		);
		await loadUsers();
	} catch (e) {
		emit("sync-error", errMsg(e, "Usage figures were not updated."));
		toast.error(errHtml(e, "Usage figures were not updated."));
	} finally {
		syncing.value = false;
	}
}

onMounted(loadUsers);
defineExpose({ loadUsers, onSync, syncing });
</script>
