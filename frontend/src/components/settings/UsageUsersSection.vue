<template>
	<div class="flex min-w-0 flex-col gap-3" data-testid="users-usage-section">
		<div
			v-if="loadError"
			class="flex flex-col items-center gap-3 rounded-lg border border-outline-gray-1 bg-surface-gray-1 py-10 text-center"
		>
			<FeatherIcon name="alert-triangle" class="size-8 text-ink-gray-4" />
			<span class="text-base text-ink-gray-6">Could not load user usage.</span>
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
					· Click a user for full usage report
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

			<div
				v-else
				class="overflow-hidden rounded-lg border border-outline-gray-1 bg-surface-white"
			>
				<div
					class="hidden items-center gap-3.5 border-b border-outline-gray-1 bg-surface-gray-1 px-3 py-2 text-xs font-medium text-ink-gray-6 sm:grid sm:grid-cols-[minmax(0,1.5fr)_minmax(0,1.8fr)_minmax(0,1.2fr)_minmax(0,0.85fr)_1.25rem]"
				>
					<div>User</div>
					<div>Tokens spent</div>
					<div>Token cap</div>
					<div>Last activity</div>
					<div aria-hidden="true" />
				</div>

				<div
					v-for="u in filteredUsers"
					:key="u.user"
					class="flex cursor-pointer flex-col gap-2 border-b border-outline-gray-1 px-3 py-3 transition-colors last:border-b-0 hover:bg-surface-gray-1 sm:grid sm:grid-cols-[minmax(0,1.5fr)_minmax(0,1.8fr)_minmax(0,1.2fr)_minmax(0,0.85fr)_1.25rem] sm:items-center sm:gap-3.5"
					data-testid="user-usage-row"
					@click="openReport(u)"
				>
					<button
						type="button"
						class="flex min-w-0 items-center gap-1.5 text-left focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-outline-gray-4"
						:aria-label="`Open usage report for ${u.full_name || u.user}`"
						@click.stop="openReport(u)"
					>
						<div class="min-w-0">
							<div class="truncate text-sm font-medium text-ink-gray-9">
								{{ u.full_name || u.user }}
							</div>
							<div class="truncate text-xs text-ink-gray-5">{{ u.user }}</div>
						</div>
					</button>

					<div class="min-w-0 tabular-nums">
						<template v-if="u.monthly_token_limit > 0">
							<UsageLimitBar
								:used-pct="rawPct(u)"
								:aria-label="`${u.full_name || u.user} token usage`"
							/>
							<div
								class="mt-1 flex flex-wrap items-center gap-x-2 text-xs text-ink-gray-6"
							>
								<span>
									{{ fmtTokens(limitWindow(u).used) }} of
									{{ fmtTokens(u.monthly_token_limit) }}
									{{ limitWindow(u).label }} · {{ pct(u) }}%
								</span>
								<Badge
									v-if="limitStatus(u)"
									theme="red"
									variant="subtle"
									size="sm"
									:label="limitStatus(u)"
								/>
							</div>
						</template>
						<div v-else class="text-xs text-ink-gray-6">
							<template
								v-if="u.month_tokens !== undefined && u.month_tokens !== null"
							>
								{{ fmtTokens(u.month_tokens) }} this month ·
								{{ fmtTokens(u.total_tokens) }} total · unlimited
							</template>
							<template v-else>
								{{ fmtTokens(u.total_tokens) }} total · unlimited
							</template>
						</div>
					</div>

					<div
						class="flex items-center justify-between gap-1.5 sm:justify-start"
						@click.stop
					>
						<span class="text-sm text-ink-gray-8">{{ limitText(u) }}</span>
						<div class="flex items-center gap-0.5">
							<Button
								variant="ghost"
								size="sm"
								icon="edit-2"
								:tooltip="`Edit token limit for ${u.full_name || u.user}`"
								:aria-label="`Edit token limit for ${u.full_name || u.user}`"
								@click="openEditor(u)"
							/>
							<Button
								variant="ghost"
								size="sm"
								icon="rotate-ccw"
								:tooltip="`Reset token counters for ${u.full_name || u.user}`"
								:aria-label="`Reset tokens for ${u.full_name || u.user}`"
								:loading="resettingUser === u.user"
								:disabled="resettingUser === u.user"
								@click="onResetTokens(u)"
							/>
						</div>
					</div>

					<div class="text-xs text-ink-gray-5">
						{{ u.last_usage_at ? timeAgo(u.last_usage_at) : "-" }}
					</div>
					<FeatherIcon
						name="chevron-right"
						class="hidden size-4 text-ink-gray-4 sm:block"
						aria-hidden="true"
					/>
				</div>
			</div>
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
import { Badge, Button, FeatherIcon, FormControl, toast } from "frappe-ui";
import { timeAgo } from "@/utils/datetime";
import { fmtTokens, limitWindow } from "@/lib/tokens.js";
import JvSpinner from "@/components/JvSpinner.vue";
import UsageLimitBar from "@/components/settings/UsageLimitBar.vue";
import TokenLimitDialog from "@/components/settings/TokenLimitDialog.vue";
import UserUsageReportDialog from "@/components/settings/UserUsageReportDialog.vue";
import * as api from "@/api";
import { errHtml, errMessage as errMsg } from "@/lib/errors";
import { confirm, confirmState } from "@/composables/useConfirm";

defineProps({
	showSyncAction: { type: Boolean, default: false },
});
const emit = defineEmits(["sync-error"]);

const users = ref([]);
const loading = ref(false);
const loadError = ref(false);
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

async function loadUsers() {
	if (typeof api.adminListUserUsage !== "function") return true;
	loading.value = true;
	loadError.value = false;
	try {
		const res = await api.adminListUserUsage();
		if (res && res.ok === false) {
			loadError.value = true;
			return false;
		}
		const rows = (res && res.data) || [];
		users.value = rows.map((u) => ({ ...u, per_model: u.per_model || [] }));
		return true;
	} catch {
		loadError.value = true;
		return false;
	} finally {
		loading.value = false;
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
async function onResetTokens(u) {
	if (!u || !u.user || resettingUser.value) return;
	const ok = await confirm({
		title: `Reset tokens · ${u.full_name || u.user}`,
		message: `Reset ${
			u.full_name || u.user
		}'s current window, monthly, total, and per-model token counters to 0? Historical usage logs will remain unchanged.`,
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
		u.total_tokens = 0;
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

async function onSync() {
	syncing.value = true;
	emit("sync-error", "");
	try {
		const res = await api.adminSyncUsage();
		if (res && res.ok === false) {
			const msg = res.reason || "Sync failed.";
			emit("sync-error", msg);
			toast.error(msg);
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
		emit("sync-error", errMsg(e));
		toast.error(errHtml(e));
	} finally {
		syncing.value = false;
	}
}

onMounted(loadUsers);
defineExpose({ loadUsers, onSync, syncing });
</script>
