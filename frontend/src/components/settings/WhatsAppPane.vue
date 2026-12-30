<template>
	<SettingsPane
		title="WhatsApp"
		description="Send invoices and payment reminders to customers, and let your team ask Jarvis for work, on WhatsApp."
		:error="error"
	>
		<div v-if="loading && !loaded" class="grid place-items-center py-10">
			<JvSpinner />
		</div>

		<div v-else-if="loadFailed" class="flex flex-col items-center gap-3 py-12 text-center">
			<FeatherIcon name="alert-triangle" class="size-8 text-ink-gray-4" />
			<span class="text-base text-ink-gray-6">Could not load WhatsApp.</span>
			<Button
				variant="subtle"
				label="Retry"
				iconLeft="refresh-cw"
				:loading="loading"
				@click="load"
			/>
		</div>

		<p v-else-if="!status.available" class="text-base text-ink-gray-6">
			WhatsApp isn't set up on this Jarvis server yet. Contact Jarvis support.
		</p>

		<!-- Built only from the Connectors page's parts: ConnectorsPane's section
		     headers and empty boxes, ConnectorRow's rows and ghost icon buttons,
		     AddConnectorDialog's scrolling list and ToggleRow's setting row. -->
		<div v-else class="flex flex-col gap-7">
			<!-- ══════════════ Number ══════════════ -->
			<div class="flex flex-col gap-3.5">
				<div class="flex flex-wrap items-baseline gap-2">
					<h3 class="text-base font-semibold text-ink-gray-9">Number</h3>
					<span class="text-xs text-ink-gray-5">- The number customers see.</span>
				</div>

				<div
					v-if="!accounts.length"
					class="flex flex-col items-center gap-3 rounded-xl border border-dashed border-outline-gray-2 bg-surface-gray-1/40 px-4 py-7 text-center"
				>
					<FeatherIcon name="phone" class="size-5 text-ink-gray-4" />
					<div class="max-w-sm text-xs text-ink-gray-5">
						Connect your business number to send invoices, and to let your team ask
						Jarvis on WhatsApp.
					</div>
					<Button
						variant="solid"
						label="Connect WhatsApp"
						:loading="connecting"
						@click="showConnect = true"
					/>
				</div>

				<div
					v-for="account in accounts"
					:key="account.phone_number_id"
					class="flex min-w-0 items-center justify-between gap-3 rounded-xl border border-outline-gray-1 bg-surface-white px-4 py-3"
				>
					<div class="flex min-w-0 flex-1 items-center gap-3.5">
						<div
							class="flex size-8 shrink-0 items-center justify-center rounded-lg border border-outline-gray-1 bg-surface-gray-1"
						>
							<FeatherIcon name="phone" class="size-4 text-ink-gray-7" />
						</div>
						<div class="min-w-0 flex-1">
							<div class="flex flex-wrap items-center gap-2">
								<span class="truncate text-sm font-medium text-ink-gray-9">
									{{ account.display_phone_number || account.phone_number_id }}
								</span>
								<Badge
									variant="subtle"
									size="sm"
									:label="settling(account) ? 'Finishing setup' : account.status"
									:theme="theme(account.status)"
								/>
							</div>
							<div
								v-if="account.last_error"
								class="mt-0.5 break-words text-xs"
								:class="settling(account) ? 'text-ink-amber-3' : 'text-ink-red-4'"
							>
								{{ account.last_error }}
							</div>
							<div
								v-else-if="accountLine(account)"
								class="mt-0.5 text-xs text-ink-gray-5"
								:class="{ truncate: !settling(account) }"
							>
								{{ accountLine(account) }}
							</div>
						</div>
					</div>
					<div class="flex shrink-0 items-center gap-1">
						<Button
							v-if="isResumable(account.status)"
							variant="ghost"
							size="sm"
							icon="rotate-cw"
							:tooltip="'Retry setup'"
							:loading="busy === account.phone_number_id"
							@click="retry(account)"
						/>
						<Button
							v-if="needsReconnect(account.status)"
							variant="ghost"
							size="sm"
							icon="link"
							:tooltip="'Connect again'"
							:loading="connecting"
							@click="showConnect = true"
						/>
						<Button
							variant="ghost"
							size="sm"
							theme="red"
							icon="trash-2"
							:tooltip="'Disconnect'"
							@click="confirmDisconnect(account)"
						/>
					</div>
				</div>

				<div v-if="waiting && !accounts.some(settling)" class="text-xs text-ink-gray-5">
					Waiting for you to finish in the Facebook window…
					<a
						v-if="connectUrl"
						:href="connectUrl"
						target="_blank"
						rel="noopener"
						class="underline"
					>
						Open it again
					</a>
				</div>
			</div>

			<!-- ══════════════ Templates ══════════════ -->
			<div v-if="isActive" class="flex flex-col gap-3.5">
				<div class="flex items-center justify-between gap-3">
					<div class="flex flex-wrap items-baseline gap-2">
						<h3 class="text-base font-semibold text-ink-gray-9">Templates</h3>
						<span class="text-xs text-ink-gray-5">- Meta reviews each one.</span>
					</div>
					<div class="flex shrink-0 items-center gap-1">
						<Button
							variant="ghost"
							size="sm"
							icon="refresh-cw"
							:tooltip="'Refresh from Meta'"
							:loading="refreshing"
							@click="refreshTemplates"
						/>
						<Button
							variant="ghost"
							size="sm"
							icon="plus"
							:tooltip="'New template'"
							@click="showNew = true"
						/>
					</div>
				</div>

				<div
					v-if="!status.templates.length"
					class="flex flex-col items-center gap-1 rounded-xl border border-dashed border-outline-gray-2 bg-surface-gray-1/40 py-7 text-center"
				>
					<FeatherIcon name="message-square" class="size-5 text-ink-gray-4" />
					<div class="text-xs text-ink-gray-5">No templates yet.</div>
				</div>

				<!-- Scrolls on its own, so a long list keeps Sending in view. -->
				<div
					v-else
					class="jv-scroll-overlay flex max-h-80 flex-col gap-2.5 overflow-y-auto pr-1"
				>
					<div
						v-for="t in status.templates"
						:key="keyOf(t)"
						class="flex min-w-0 shrink-0 items-center justify-between gap-3 rounded-xl border border-outline-gray-1 bg-surface-white px-4 py-3"
					>
						<div class="flex min-w-0 flex-1 items-center gap-3.5">
							<div
								class="flex size-8 shrink-0 items-center justify-center rounded-lg border border-outline-gray-1 bg-surface-gray-1"
							>
								<FeatherIcon
									:name="hasDocument(t) ? 'file-text' : 'message-square'"
									class="size-4 text-ink-gray-7"
								/>
							</div>
							<div class="min-w-0 flex-1">
								<div class="flex flex-wrap items-center gap-2">
									<span class="truncate text-sm font-medium text-ink-gray-9">
										{{ t.name }}
									</span>
									<Badge
										variant="subtle"
										size="sm"
										:label="templateStatus(t.status)"
										:theme="statusTheme(t.status)"
									/>
								</div>
								<div
									v-if="t.reason"
									class="mt-0.5 truncate text-xs text-ink-red-4"
								>
									{{ pretty(t.reason) }}
								</div>
								<div v-else class="mt-0.5 truncate text-xs text-ink-gray-5">
									{{ templateLine(t) }}
								</div>
							</div>
						</div>
						<div class="flex shrink-0 items-center gap-1">
							<!-- Fixed lanes, so the icons line up down the list. A template
							     that cannot be sent keeps its Send test lane empty. -->
							<Button
								v-if="t.status === 'APPROVED'"
								variant="ghost"
								size="sm"
								icon="send"
								:tooltip="'Send test'"
								@click="testTemplate = t"
							/>
							<span v-else class="size-7 shrink-0" aria-hidden="true" />
							<Button
								variant="ghost"
								size="sm"
								icon="git-merge"
								:tooltip="'Map values'"
								@click="mappingTemplate = t"
							/>
							<Button
								variant="ghost"
								size="sm"
								theme="red"
								icon="trash-2"
								:tooltip="'Delete'"
								@click="confirmDeleteTemplate(t)"
							/>
						</div>
					</div>
				</div>
			</div>

			<!-- ══════════════ Sending ══════════════ -->
			<div class="flex flex-col gap-3.5">
				<h3 class="text-base font-semibold text-ink-gray-9">Sending</h3>
				<div class="flex items-start justify-between gap-4 py-3">
					<div class="flex flex-col gap-0.5">
						<span class="text-base font-medium text-ink-gray-8">Default country</span>
						<span class="max-w-lg text-p-sm text-ink-gray-6">
							For customer numbers saved without a + code. Meta bills each message to
							the payment method in your Meta Business Suite, with no markup from us.
						</span>
					</div>
					<div class="w-60 shrink-0">
						<CountryPicker
							:model-value="country"
							:countries="status.country_codes || []"
							@update:model-value="saveCountry"
						/>
					</div>
				</div>
			</div>

			<WhatsAppConnectDialog v-model="showConnect" @start="connect" />
			<WhatsAppTemplateDialog
				v-model="showNew"
				:presets="status.presets"
				@created="onCreated"
			/>
			<WhatsAppMappingDialog
				:model-value="!!mappingTemplate"
				:template="mappingTemplate"
				:facts="status.facts || []"
				@update:model-value="(v) => !v && (mappingTemplate = null)"
				@saved="onCreated"
			/>
			<WhatsAppTestDialog
				:model-value="!!testTemplate"
				:template="testTemplate"
				@update:model-value="(v) => !v && (testTemplate = null)"
			/>
		</div>
		<!-- Outside the states above: a manager must be able to turn a person off while the
		     Jarvis server, and so the number's status, is slow or cannot be reached. -->
		<WhatsAppAssistant v-if="!loaded || loadFailed || status.available" class="mt-7" />
		<!-- Confirm for delete and disconnect: a frappe-ui Dialog like the others here, so it
			     opens on top of the Settings dialog. -->
		<Dialog v-model="confirmOpen" :options="{ title: pending?.title || '' }">
			<template #body-content>
				<p class="text-p-base text-ink-gray-7">{{ pending?.message }}</p>
			</template>
			<template #actions>
				<div class="flex items-center justify-end gap-2">
					<Button label="Cancel" :disabled="confirming" @click="confirmOpen = false" />
					<Button
						variant="solid"
						theme="red"
						:label="pending?.label"
						:loading="confirming"
						@click="runPending"
					/>
				</div>
			</template>
		</Dialog>
	</SettingsPane>
</template>

<script setup>
import { computed, onBeforeUnmount, onMounted, ref } from "vue";
import { Badge, Button, Dialog, FeatherIcon, toast } from "frappe-ui";
import JvSpinner from "@/components/JvSpinner.vue";
import CountryPicker from "@/components/settings/CountryPicker.vue";
import SettingsPane from "@/components/settings/SettingsPane.vue";
import WhatsAppAssistant from "@/components/settings/WhatsAppAssistant.vue";
import WhatsAppConnectDialog from "@/components/settings/WhatsAppConnectDialog.vue";
import WhatsAppTemplateDialog from "@/components/settings/WhatsAppTemplateDialog.vue";
import WhatsAppTestDialog from "@/components/settings/WhatsAppTestDialog.vue";
import WhatsAppMappingDialog from "@/components/settings/WhatsAppMappingDialog.vue";
import { keyOf, statusTheme } from "@/components/settings/whatsappTemplates";
import {
	whatsappConnect,
	whatsappDeleteTemplate,
	whatsappDisconnect,
	whatsappRefreshTemplates,
	whatsappRetrySetup,
	whatsappSetCountryCode,
	whatsappStatus,
} from "@/api";
import { errHtml, escapeHtml } from "@/lib/errors";

const POLL_MS = 3000;
const POLL_LIMIT_MS = 5 * 60 * 1000;
const POPUP_NAME = "jarvis-whatsapp-connect";
const POPUP_FEATURES = "width=560,height=760";
const RESUMABLE = ["Token Exchanged", "Subscribed", "Sync Pending"];

const status = ref({ available: false, accounts: [], templates: [], presets: [] });
const loaded = ref(false);
const loading = ref(false);
const loadFailed = ref(false);
const error = ref("");
const connecting = ref(false);
const waiting = ref(false);
const connectUrl = ref("");
const busy = ref("");
const country = ref("");
const refreshing = ref(false);
const showConnect = ref(false);
const showNew = ref(false);
const testTemplate = ref(null);
const mappingTemplate = ref(null);
let timer = null;
// Each startPolling() gets a new number. A tick from an older run that was still
// waiting on the server sees the change and stops, so two chains never run at once.
let pollRun = 0;

const isActive = computed(() => status.value.accounts.some((a) => a.status === "Active"));
// A disconnected number stays on admin for the record, but is no longer this site's.
const accounts = computed(() => status.value.accounts.filter((a) => a.status !== "Disconnected"));

// Only the dialling code is stored, and some codes are shared. Show the main country for those.
const MAIN_COUNTRY = {
	1: "United States",
	7: "Russian Federation",
	44: "United Kingdom",
	61: "Australia",
};
const countries = computed(() => status.value.country_codes || []);
const codeOf = (name) => countries.value.find((c) => c.country === name)?.code || "";

function countryFor(code) {
	if (!code) return "";
	const list = countries.value;
	return (
		(list.find((c) => c.country === MAIN_COUNTRY[code]) || list.find((c) => c.code === code))
			?.country || ""
	);
}

const isResumable = (s) => RESUMABLE.includes(s);
// A number that stays on the WhatsApp Business app: Jarvis keeps trying by itself for up to a
// day, so an error meanwhile is only a warning.
const settling = (a) =>
	a.status === "Sync Pending" || (!!a.is_on_biz_app && isResumable(a.status));
function settlingLine(account) {
	const text = "This finishes by itself. Keep WhatsApp Business open on the phone";
	if (!account.sync_deadline) return `${text}.`;
	const by = new Date(account.sync_deadline * 1000).toLocaleString(undefined, {
		dateStyle: "medium",
		timeStyle: "short",
	});
	return `${text}. It must be done by ${by}.`;
}
// Meta sends upper-case codes such as GREEN or TIER_1K.
const pretty = (s) => (s ? s.charAt(0) + s.slice(1).toLowerCase().replace(/_/g, " ") : "");
// One muted line under the number: who it is, and how Meta rates it.
function accountLine(account) {
	if (settling(account)) return settlingLine(account);
	return [
		account.verified_name,
		account.messaging_limit_tier && limitLabel(account.messaging_limit_tier),
		account.is_on_biz_app && "Also on the WhatsApp Business app",
	]
		.filter(Boolean)
		.join(" · ");
}

// One muted line under a template: what it is for, and whether it can fill itself.
function templateLine(t) {
	const parts = [pretty(t.category), t.language];
	if (t.use_for) parts.push(FOR_LABEL[t.use_for]);
	if (!t.ready) parts.push("Values not set");
	return parts.join(" · ");
}

// A document header means the invoice PDF goes with the message.
const hasDocument = (t) =>
	(t.components || []).some((c) => c.type === "HEADER" && c.format === "DOCUMENT");

const limitLabel = (tier) => {
	const n = /^TIER_(\w+)$/.exec(tier || "")?.[1];
	if (!n) return pretty(tier);
	return n === "UNLIMITED" ? "No limit" : `${n} customers a day`;
};
const TEMPLATE_STATUS = {
	APPROVED: "Approved",
	PENDING: "In review",
	REJECTED: "Rejected",
	PAUSED: "Paused",
	DISABLED: "Disabled",
	IN_APPEAL: "In appeal",
};
const FOR_LABEL = {
	Invoice: "For unpaid invoices",
	Reminder: "For past due invoices",
	Receipt: "For paid invoices",
};
const templateStatus = (s) => TEMPLATE_STATUS[s] || pretty(s);
const needsReconnect = (s) => s === "Token Invalid" || s === "Disconnected" || s === "Failed";
const theme = (s) => (s === "Active" ? "green" : isResumable(s) ? "orange" : "red");

async function load() {
	loading.value = true;
	try {
		status.value = await whatsappStatus();
		country.value = countryFor(status.value.default_country_code || "");
		error.value = "";
		loadFailed.value = false;
	} catch (e) {
		error.value = errHtml(e, "Could not load WhatsApp.");
		// A failed poll keeps what is already on screen.
		if (!loaded.value) loadFailed.value = true;
	} finally {
		loading.value = false;
		loaded.value = true;
	}
}

async function connect() {
	connecting.value = true;
	// Open the window inside the click. Opened after the await, Safari and some
	// popup blockers refuse it, and the user would only see "Open it again".
	const popup = window.open("", POPUP_NAME, POPUP_FEATURES);
	try {
		const { connect_url } = await whatsappConnect();
		connectUrl.value = connect_url;
		if (popup && !popup.closed) popup.location.href = connect_url;
		startPolling();
	} catch (e) {
		popup?.close();
		error.value = errHtml(e, "Could not start the connection.");
	} finally {
		connecting.value = false;
	}
}

const signature = (a) => `${a.status}|${a.last_error || ""}`;

// The Facebook window finishes on its own and closes. This page only watches for the result.
// It stops when a number is Active, when setup stops with a new error (the Retry prompt is
// then on screen), or after POLL_LIMIT_MS. One request at a time, however slow the server.
function startPolling() {
	stopPolling();
	waiting.value = true;
	const run = ++pollRun;
	const started = Date.now();
	const before = new Map(status.value.accounts.map((a) => [a.phone_number_id, signature(a)]));
	// Only a number that changed counts: one that was already Active or already
	// showing an error says nothing about this connection.
	const changed = (a) => before.get(a.phone_number_id) !== signature(a);
	const tick = async () => {
		await load();
		if (run !== pollRun) return;
		const list = status.value.accounts;
		const done = list.some((a) => a.status === "Active" && changed(a));
		const stuck = list.some((a) => a.last_error && changed(a) && !settling(a));
		if (done || stuck || Date.now() - started > POLL_LIMIT_MS) {
			stopPolling();
			if (done) toast.success("WhatsApp connected");
			return;
		}
		timer = setTimeout(tick, POLL_MS);
	};
	timer = setTimeout(tick, POLL_MS);
}

function stopPolling() {
	pollRun++;
	if (timer) clearTimeout(timer);
	timer = null;
	waiting.value = false;
}

async function retry(account) {
	busy.value = account.phone_number_id;
	try {
		const result = await whatsappRetrySetup(account.phone_number_id);
		if (result?.pending) toast.info(result.message);
		else toast.success("WhatsApp connected");
	} catch (e) {
		// A toast, because the load below clears the pane's own error line.
		toast.error(errHtml(e, "Setup did not finish."));
	} finally {
		busy.value = "";
		await load();
	}
}

// Delete and disconnect ask first. `pending` is what the open confirm will do.
const pending = ref(null);
const confirming = ref(false);
const confirmOpen = computed({
	get: () => pending.value !== null,
	// Closing is ignored while the request runs, so its result is never lost.
	set: (open) => {
		if (!open && !confirming.value) pending.value = null;
	},
});

async function runPending() {
	confirming.value = true;
	try {
		await pending.value.run();
		confirming.value = false;
		pending.value = null;
	} catch (e) {
		// Stays open, so the user can try again or cancel.
		toast.error(errHtml(e, pending.value.failed));
	} finally {
		confirming.value = false;
	}
}

function confirmDisconnect(account) {
	pending.value = {
		title: "Disconnect this number?",
		message: "You will no longer be able to send WhatsApp messages from Jarvis with it.",
		label: "Disconnect",
		failed: "Could not disconnect.",
		run: async () => {
			await whatsappDisconnect(account.phone_number_id);
			toast.success("Disconnected");
			await load();
		},
	};
}

function confirmDeleteTemplate(t) {
	pending.value = {
		title: `Delete ${t.name}?`,
		message:
			`This removes the ${t.language} version from WhatsApp. ` +
			"Meta keeps an approved name blocked for 30 days, so a new template needs a different name until then.",
		label: "Delete",
		failed: "Could not delete the template.",
		run: async () => {
			const { templates } = await whatsappDeleteTemplate(keyOf(t));
			status.value = { ...status.value, templates };
			toast.success(`Deleted ${escapeHtml(t.name)}`);
		},
	};
}

async function saveCountry(name) {
	const code = codeOf(name);
	const chosen = code ? name : "";
	if (chosen === country.value) return;
	const previous = country.value;
	country.value = chosen;
	try {
		const { default_country_code } = await whatsappSetCountryCode(code);
		// Keep Canada as picked, though +1 alone would read back as the United States.
		if (default_country_code !== code) country.value = countryFor(default_country_code);
		toast.success(
			code ? `Default country set to ${escapeHtml(chosen)}` : "Default country removed"
		);
	} catch (e) {
		country.value = previous;
		error.value = errHtml(e, "Could not save the default country.");
	}
}

async function refreshTemplates() {
	refreshing.value = true;
	try {
		const { templates } = await whatsappRefreshTemplates();
		status.value = { ...status.value, templates };
	} catch (e) {
		error.value = errHtml(e, "Could not refresh the templates.");
	} finally {
		refreshing.value = false;
	}
}

function onCreated(templates) {
	status.value = { ...status.value, templates };
}

onMounted(load);
onBeforeUnmount(stopPolling);
</script>
