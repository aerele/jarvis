<template>
	<SettingsPane
		title="Add-ons"
		:description="`Give ${brand.agentName} access to apps like GitHub, Linear or Stripe, or add stacks to your agents.`"
	>
		<template v-if="loaded" #actions>
			<!-- Templates are their own page: the window closes and the page opens -->
			<Button variant="ghost" label="Templates" data-templates-link @click="goTemplates" />
			<TabButtons
				:buttons="tabButtons"
				:model-value="activeTab"
				@update:model-value="onTabChange"
			/>
		</template>

		<!-- Load failure keeps its own inline recovery rather than the pane-level
		     error slot, which is reserved for action errors (UsageAdminPane's
		     pattern) — showing the empty-state cards on a failed load would read
		     as "you have no connectors" instead of "we couldn't load them". -->
		<div v-if="loadError" class="flex flex-col items-center gap-3 py-12 text-center">
			<FeatherIcon name="alert-triangle" class="size-8 text-ink-gray-4" />
			<span class="text-base text-ink-gray-6">Could not load connectors.</span>
			<Button
				variant="subtle"
				label="Retry"
				iconLeft="refresh-cw"
				:loading="loading"
				@click="load"
			/>
		</div>

		<div v-else-if="loading && !loaded" class="grid place-items-center py-10">
			<JvSpinner />
		</div>

		<div v-else-if="activeTab === 'browse'" class="flex flex-col gap-4">
			<TabButtons
				data-market-switch
				:buttons="marketButtons"
				:model-value="marketTab"
				@update:model-value="(v) => (marketTab = v)"
			/>
			<StackMarketplace v-if="marketTab === 'stacks'" @go-agents="goAgents" />
			<ConnectorDirectory
				v-else
				:catalog="directoryCatalog"
				:installed-rows="[...shared, ...mine]"
				@add="openAddDialog"
				@add-custom="openAddCustomDialog"
				@open-settings="(section) => store.openSettings(section)"
			/>
		</div>

		<div v-else class="flex flex-col gap-7">
			<FormControl
				v-if="shared.length + mine.length > 0"
				type="text"
				placeholder="Search connectors…"
				:modelValue="installedQuery"
				@update:modelValue="(v) => (installedQuery = v)"
			>
				<template #prefix>
					<FeatherIcon name="search" class="size-3.5 text-ink-gray-5" />
				</template>
				<template v-if="installedQuery" #suffix>
					<button
						type="button"
						aria-label="Clear search"
						class="flex items-center text-ink-gray-4 hover:text-ink-gray-7"
						@click="installedQuery = ''"
					>
						<FeatherIcon name="x" class="size-3.5" />
					</button>
				</template>
			</FormControl>

			<!-- ══════════════ Shared ══════════════ -->
			<div class="flex flex-col gap-3.5">
				<div class="flex items-center justify-between gap-3">
					<div class="flex flex-wrap items-baseline gap-2">
						<h3 class="text-base font-semibold text-ink-gray-9">Shared</h3>
						<span class="text-xs text-ink-gray-5">- Set by your admin.</span>
					</div>
					<Button
						v-if="isAdmin"
						variant="ghost"
						size="sm"
						iconLeft="plus"
						label="Add connector"
						@click="openBrowse('Shared')"
					/>
				</div>

				<div
					v-if="!filteredShared.length"
					class="flex flex-col items-center gap-1 rounded-xl border border-dashed border-outline-gray-2 bg-surface-gray-1/40 py-7 text-center"
				>
					<FeatherIcon name="link-2" class="size-5 text-ink-gray-4" />
					<div class="text-xs text-ink-gray-5">
						{{
							installedQuery.trim()
								? "No matching shared connectors."
								: "No shared connectors yet."
						}}
					</div>
				</div>
				<div v-else class="flex flex-col gap-2.5">
					<ConnectorRow
						v-for="row in filteredShared"
						:key="row.name"
						:row="row"
						:can-manage="isAdmin"
						:testing="testingRow === row.name"
						:toggling="togglingRow === row.name"
						@test="test(row)"
						@edit="openEdit(row)"
						@delete="confirmDelete(row)"
						@toggle="toggleEnabled(row, $event)"
						@reload="load"
					/>
				</div>
			</div>

			<!-- ══════════════ Mine ══════════════ -->
			<div class="flex flex-col gap-3.5">
				<div class="flex items-center justify-between gap-3">
					<div class="flex flex-wrap items-baseline gap-2">
						<h3 class="text-base font-semibold text-ink-gray-9">Mine</h3>
						<span class="text-xs text-ink-gray-5">- Only you can use these.</span>
					</div>
					<Button
						variant="ghost"
						size="sm"
						iconLeft="plus"
						label="Add connector"
						@click="openBrowse('Personal')"
					/>
				</div>

				<div
					v-if="!filteredMine.length"
					class="flex flex-col items-center gap-1 rounded-xl border border-dashed border-outline-gray-2 bg-surface-gray-1/40 py-7 text-center"
				>
					<FeatherIcon name="link-2" class="size-5 text-ink-gray-4" />
					<div class="text-xs text-ink-gray-5">
						{{
							installedQuery.trim()
								? "No matching personal connectors."
								: "No personal connectors yet."
						}}
					</div>
				</div>
				<div v-else class="flex flex-col gap-2.5">
					<ConnectorRow
						v-for="row in filteredMine"
						:key="row.name"
						:row="row"
						:can-manage="true"
						:testing="testingRow === row.name"
						:toggling="togglingRow === row.name"
						@test="test(row)"
						@edit="openEdit(row)"
						@delete="confirmDelete(row)"
						@toggle="toggleEnabled(row, $event)"
						@reload="load"
					/>
				</div>
			</div>
		</div>

		<AddConnectorDialog
			v-model="addOpen"
			:scope="addScope"
			:preset="addPreset"
			:redirect-uri="redirectUri"
			:connector="editingRow"
			:catalog="catalog"
			@saved="onSaved"
			@kept="load"
			@deleted="load"
		/>
	</SettingsPane>
</template>

<script setup>
// MCP Connectors settings pane (MCP_CONNECTORS_PLAN.md P4). One per-user pane,
// two sections — copies PersonalisationSettings' two-section list idiom (rows
// with a Badge + Switch + ghost icon Buttons, an empty-state card per section,
// confirmDialog for delete, JvSpinner while loading) rather than inventing a
// new list shape.
//
// "Shared" rows are admin-managed (this pane is deliberately lean); a plain
// user sees them read-only (no edit/delete/toggle) but MAY still press Test —
// connectors_api.test_connector is gated on read, not write, so any tenant
// user can run a live health probe on a Shared connector. "Mine" rows are
// fully owned by the caller. isAdmin reuses SettingsDialog's own gate
// (is_system_manager OR is_jarvis_admin) rather than inventing a second one.
import { computed, onMounted, ref } from "vue";
import { useRouter } from "vue-router";
import { Button, FeatherIcon, FormControl, TabButtons, confirmDialog, toast } from "frappe-ui";
import JvSpinner from "@/components/JvSpinner.vue";
import SettingsPane from "@/components/settings/SettingsPane.vue";
import AddConnectorDialog from "@/components/settings/AddConnectorDialog.vue";
import ConnectorDirectory from "@/components/settings/ConnectorDirectory.vue";
import ConnectorRow from "@/components/settings/ConnectorRow.vue";
import StackMarketplace from "@/components/settings/StackMarketplace.vue";
import { deleteConnector, listConnectors, testConnector, updateConnector } from "@/api";
import { brand } from "@/branding";
import { errHtml } from "@/lib/errors";
import { useShellStore } from "@/stores/shell";

const store = useShellStore();
const router = useRouter();
const isAdmin = !!window.is_system_manager || !!window.is_jarvis_admin;

const loading = ref(false);
const loaded = ref(false);
const loadError = ref(false);
const shared = ref([]);
const mine = ref([]);
// The site-wide OAuth callback address (jarvis.chat.connectors_api.oauth_redirect_uri) -
// AddConnectorDialog needs this for a bring-your-own-app static preset's "register
// your app" step BEFORE any row exists, so it comes off list_connectors rather than
// a row's own oauth status.
const redirectUri = ref("");
// The connector preset catalog (jarvis/connectors/catalog.py) - drives
// ConnectorDirectory's grid and AddConnectorDialog's per-preset copy.
const catalog = ref([]);
// WhatsApp is set up in its own Settings section (number, templates), not as a
// connector, so its card only opens that section. Admins only, like the section.
// Meta's own WhatsApp app stays out of the grid: it would be a second WhatsApp.
const WHATSAPP_CARD = {
	name: "WhatsApp",
	key: "whatsapp",
	category: "communication",
	description: "Invoices, payment reminders and message templates",
	settings_section: "whatsapp",
};
const directoryCatalog = computed(() => {
	const apps = catalog.value.filter((entry) => entry.key !== "whatsapp_business");
	return isAdmin ? [...apps, WHATSAPP_CARD] : apps;
});
// Two independent per-row flags — a Test press only ever sets testingRow, a
// Switch flip only ever sets togglingRow, so neither control's spinner reads
// the other action's state.
const testingRow = ref("");
const togglingRow = ref("");
const installedQuery = ref("");

function filterAndSortRows(rows) {
	const q = installedQuery.value.trim().toLowerCase();
	const filtered = q
		? rows.filter(
				(r) =>
					(r.label || "").toLowerCase().includes(q) ||
					(r.preset || "").toLowerCase().includes(q)
		  )
		: rows;
	return [...filtered].sort((a, b) => Number(!!b.enabled) - Number(!!a.enabled));
}

const filteredShared = computed(() => filterAndSortRows(shared.value));
const filteredMine = computed(() => filterAndSortRows(mine.value));

async function load({ silent = false } = {}) {
	if (!silent) {
		loading.value = true;
		loadError.value = false;
	}
	try {
		const res = await listConnectors();
		shared.value = res.shared || [];
		mine.value = res.mine || [];
		redirectUri.value = res.oauth_redirect_uri || "";
		catalog.value = res.catalog || [];
		loaded.value = true;
	} catch (e) {
		if (!silent) loadError.value = true;
	} finally {
		if (!silent) loading.value = false;
	}
}

// ── Installed / Browse tabs ─────────────────────────────────────────────────
// Two-tab pane (Option B, chosen 2026-09-06): the old per-section "Add
// connector" buttons and the composer's "Browse connectors" intent all just
// switch here now - every connector is picked from the catalog grid, never
// from a Select inside the dialog.
const activeTab = ref("installed");
const tabButtons = computed(() => [
	{ label: `Installed · ${shared.value.length + mine.value.length}`, value: "installed" },
	{ label: "Browse", value: "browse" },
]);

// Inside Browse: Apps (the connector directory) or Stacks (added per agent).
const marketTab = ref("apps");
const marketButtons = [
	{ label: "Apps", value: "apps" },
	{ label: "Stacks", value: "stacks" },
];
function goTemplates() {
	store.settingsOpen = false;
	router.push({ name: "AgentsTemplates" });
}
function goAgents() {
	store.settingsOpen = false;
	router.push("/agents");
}

// ── add / edit dialog ───────────────────────────────────────────────────────
const addOpen = ref(false);
const addScope = ref("Personal");
// Who the next connector is for, set by the section's Add button that opened
// Browse. Anything else that lands on Browse (the tab, the composer) is Only me.
const browseScope = ref("Personal");
// The Browse card's preset name, or "Custom URL" for the footer's own link -
// AddConnectorDialog opens straight onto this app, no in-dialog picker.
const addPreset = ref("");
const editingRow = ref(null);

function openBrowse(scope, tab = "apps") {
	browseScope.value = scope;
	activeTab.value = "browse";
	marketTab.value = tab;
	load({ silent: true });
}
function onTabChange(tab) {
	browseScope.value = "Personal";
	activeTab.value = tab;
	if (tab === "browse") load({ silent: true });
}
function openAddDialog(preset) {
	const scope = isAdmin ? browseScope.value : "Personal";
	// One row per app and scope (the server refuses a second): open the one already
	// there, such as a Personal row with saved app details that never signed in.
	const existing =
		preset !== "Custom URL" &&
		((scope === "Personal" ? mine.value : shared.value).find((row) => row.preset === preset) ||
			installedSharedSignIn(preset));
	if (existing) {
		openEdit(existing);
		return;
	}
	editingRow.value = null;
	addPreset.value = preset;
	addScope.value = scope;
	addOpen.value = true;
}
// A plain user with no row of their own signs in on the Shared row an admin
// installed (its app registered), rather than starting a Personal row that needs
// their own app. An admin picks Shared or Mine on purpose, so this is not for them.
function installedSharedSignIn(preset) {
	if (isAdmin) return null;
	return shared.value.find(
		(row) => row.preset === preset && row.auth_method === "OAuth" && !row.needs_static_client
	);
}
function openAddCustomDialog() {
	openAddDialog("Custom URL");
}
function openEdit(row) {
	editingRow.value = row;
	// The row lives on the Installed tab - land there under the dialog so its
	// context matches whatever the dialog just did (an OAuth return, a
	// deliberate Edit press, both already came from Installed anyway).
	activeTab.value = "installed";
	addOpen.value = true;
}
function onSaved() {
	load();
	activeTab.value = "installed";
}
// Consumes the one-shot intent left by store.openSettings("connectors", ...)
// - the composer's "Browse connectors" link sets one, landing the viewer on
// this same Browse tab.
function applySettingsIntent() {
	const intent = store.takeSettingsIntent();
	if (!intent || !intent.browse) return;
	// A named app (the chat's Connect card): straight to that app's own add dialog.
	if (intent.open) return openAddDialog(String(intent.open));
	// Everything lands on Apps unless the intent asks for Stacks.
	openBrowse("Personal", intent.tab === "stacks" ? "stacks" : "apps");
}

// ── row actions ──────────────────────────────────────────────────────────
async function test(row) {
	testingRow.value = row.name;
	try {
		const res = await testConnector(row.name);
		row.last_test_status = res && res.ok ? "Passed" : "Failed";
		row.last_test_at = new Date().toISOString();
		// The provider revoked the sign-in and the server dropped it: show the row
		// as not connected, as after Disconnect.
		if (res && res.signed_out) {
			row.oauth_connected = false;
			row.signin_missing_scopes = false;
		}
		if (res && "signin_missing_scopes" in res) {
			row.signin_missing_scopes = !!res.signin_missing_scopes;
		}
		if (res && res.ok) {
			const n = (res.tools || []).length;
			toast.success(`Connected, ${n} ${n === 1 ? "action" : "actions"} found`);
		} else {
			toast.error(
				errHtml({ message: (res && res.error && res.error.message) || "" }, "Test failed.")
			);
		}
	} catch (e) {
		toast.error(errHtml(e));
	} finally {
		testingRow.value = "";
	}
}

async function toggleEnabled(row, value) {
	const prev = row.enabled;
	row.enabled = value;
	togglingRow.value = row.name;
	try {
		await updateConnector(row.name, { enabled: value ? 1 : 0 });
		toast.success(value ? "Connector enabled" : "Connector disabled");
	} catch (e) {
		row.enabled = prev;
		toast.error(errHtml(e));
	} finally {
		togglingRow.value = "";
	}
}

function confirmDelete(row) {
	confirmDialog({
		title: "Delete this connector?",
		message: `${brand.agentName} will no longer be able to use "${row.label}". This cannot be undone.`,
		onConfirm: async ({ hideDialog }) => {
			try {
				await deleteConnector(row.name);
				hideDialog();
				toast.success("Connector deleted");
				load();
			} catch (e) {
				toast.error(errHtml(e));
			}
		},
	});
}

// ── OAuth return (design §7) ─────────────────────────────────────────────
// The provider round-trips the browser back to "...?settings=connectors&oauth=
// <name>" on success, or "...&oauth_error=expired|denied" on a failed/denied
// sign-in (AppShell's own ?settings= deep link opens this pane; that read
// already strips "settings" from the URL by the time this pane mounts, but
// leaves "oauth"/"oauth_error" alone). Read with URLSearchParams +
// history.replaceState, the same low-level idiom AppShell uses for that same
// one-time external-redirect deep link - NOT useRoute()/vue-router, whose
// reactive query would not reliably reflect a plain history.replaceState the
// router never drove.
//
// Reopening the row's own dialog (rather than a bare toast) matters: the row
// startOauthConnect created has no allowed actions yet and is not enabled -
// landing the user straight on the Test connection step (resetForEdit sees
// oauth_connected=true) is what gets them to a saved, enabled connector.
function consumeOauthReturn() {
	const params = new URLSearchParams(window.location.search);
	const name = params.get("oauth");
	const error = params.get("oauth_error");
	if (!name && !error) return null;
	params.delete("oauth");
	params.delete("oauth_error");
	const query = params.toString();
	const url = window.location.pathname + (query ? `?${query}` : "") + window.location.hash;
	history.replaceState(history.state, "", url);
	return { name, error };
}

onMounted(async () => {
	const oauthReturn = consumeOauthReturn();
	await load();
	applySettingsIntent();
	if (!oauthReturn) return;
	if (oauthReturn.error) {
		toast.error("Sign-in didn't complete. Try again.");
		return;
	}
	const row = [...shared.value, ...mine.value].find((r) => r.name === oauthReturn.name);
	// Only land on the Edit dialog when the user can actually manage this row (an
	// own Personal row, or a Shared row and they're an admin). A non-admin who
	// just connected a Shared row cannot Save its allowed actions, so a bare
	// confirmation is the right ending for them.
	if (row && (row.scope !== "Shared" || isAdmin)) openEdit(row);
	else toast.success("Connected.");
});
</script>
