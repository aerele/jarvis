<template>
	<SettingsPane
		title="WhatsApp"
		description="Send invoices and payment reminders to customers on WhatsApp."
		:error="error"
	>
		<div v-if="loading && !loaded" class="grid place-items-center py-10">
			<JvSpinner />
		</div>

		<p v-else-if="loadFailed" class="text-base text-ink-gray-6">Reopen this page to try again.</p>

		<p v-else-if="!status.available" class="text-base text-ink-gray-6">
			WhatsApp isn't set up on this Jarvis server yet. Contact Jarvis support.
		</p>

		<div v-else class="flex flex-col gap-8">
			<section class="flex flex-col gap-3">
				<h3 class="text-base font-semibold text-ink-gray-9">Number</h3>

				<div v-if="!accounts.length" class="flex flex-col items-start gap-3">
					<p class="max-w-md text-p-sm text-ink-gray-6">
						Sign in with Facebook in a new window, and pick or create your WhatsApp Business
						account there.
					</p>
					<Button variant="solid" label="Connect WhatsApp" :loading="connecting" @click="connect" />
				</div>

				<div v-for="account in accounts" :key="account.phone_number_id" class="flex flex-col gap-3">
					<div class="flex items-center justify-between gap-4">
						<div class="flex min-w-0 flex-col gap-0.5">
							<span class="text-lg font-medium text-ink-gray-9">
								{{ account.display_phone_number || account.phone_number_id }}
							</span>
							<span v-if="account.verified_name" class="text-sm text-ink-gray-6">
								{{ account.verified_name }}
							</span>
						</div>
						<Badge :label="account.status" :theme="theme(account.status)" />
					</div>
					<p v-if="account.last_error" class="text-p-sm text-ink-red-4">{{ account.last_error }}</p>
					<div
						v-if="account.quality_rating || account.messaging_limit_tier"
						class="flex flex-col divide-y divide-outline-gray-1"
					>
						<KvRow v-if="account.quality_rating" label="Quality" :value="pretty(account.quality_rating)" />
						<KvRow
							v-if="account.messaging_limit_tier"
							label="Daily limit"
							:value="limitLabel(account.messaging_limit_tier)"
						/>
					</div>
					<div class="flex items-center gap-2">
						<Button
							v-if="isResumable(account.status)"
							variant="subtle"
							label="Retry setup"
							:loading="busy === account.phone_number_id"
							@click="retry(account)"
						/>
						<Button
							v-if="needsReconnect(account.status)"
							variant="subtle"
							label="Connect again"
							:loading="connecting"
							@click="connect"
						/>
						<Button
							class="ml-auto"
							variant="ghost"
							theme="red"
							label="Disconnect"
							@click="confirmDisconnect(account)"
						/>
					</div>
				</div>

				<p v-if="waiting" class="text-sm text-ink-gray-6">
					Waiting for you to finish in the Facebook window…
					<a v-if="connectUrl" :href="connectUrl" target="_blank" rel="noopener" class="underline">
						Open it again
					</a>
				</p>
			</section>

			<section v-if="isActive" class="flex flex-col gap-3">
				<div class="flex items-center justify-between gap-4">
					<h3 class="text-base font-semibold text-ink-gray-9">Templates</h3>
					<div class="flex gap-2">
						<Button variant="ghost" label="Refresh" :loading="refreshing" @click="refreshTemplates" />
						<Button variant="subtle" label="New template" @click="showNew = true" />
					</div>
				</div>
				<p class="max-w-md text-p-sm text-ink-gray-6">
					Every message goes out through a template. Meta reviews each one, usually within minutes.
				</p>
				<p v-if="!status.templates.length" class="py-2 text-sm text-ink-gray-6">
					No templates yet. Start from the invoice, reminder or receipt preset.
				</p>
				<div v-else class="flex flex-col divide-y divide-outline-gray-1">
					<div v-for="t in status.templates" :key="keyOf(t)" class="flex items-center gap-3 py-2.5">
						<div class="flex min-w-0 flex-1 flex-col gap-0.5">
							<span class="truncate text-base text-ink-gray-8">{{ t.name }}</span>
							<span class="text-sm text-ink-gray-6">
								{{ pretty(t.category) }} · {{ t.language }}<template v-if="t.use_for"> · {{ FOR_LABEL[t.use_for] }}</template>
							</span>
							<span v-if="!t.ready" class="text-sm text-ink-amber-3">Values not set</span>
							<span v-if="t.reason" class="text-sm text-ink-red-4">{{ pretty(t.reason) }}</span>
						</div>
						<div class="flex w-24 shrink-0 justify-end">
							<Badge :label="templateStatus(t.status)" :theme="statusTheme(t.status)" />
						</div>
						<div class="flex w-20 shrink-0 justify-end">
							<Button variant="ghost" label="Values" @click="mappingTemplate = t" />
						</div>
						<div class="flex w-24 shrink-0 justify-end">
							<Button
								v-if="t.status === 'APPROVED'"
								variant="ghost"
								label="Send test"
								@click="testTemplate = t"
							/>
						</div>
					</div>
				</div>
			</section>

			<section class="flex flex-col gap-3">
				<h3 class="text-base font-semibold text-ink-gray-9">Sending</h3>
				<div class="flex items-center justify-between gap-6">
					<div class="flex flex-col gap-0.5">
						<span class="text-base text-ink-gray-8">Default country</span>
						<span class="text-p-sm text-ink-gray-6">For customer numbers saved without a + code.</span>
					</div>
					<div class="w-60 shrink-0">
						<CountryPicker
							:model-value="country"
							:countries="status.country_codes || []"
							@update:model-value="saveCountry"
						/>
					</div>
				</div>
			</section>

			<p class="max-w-md text-p-sm text-ink-gray-5">
				Meta bills template messages to the payment method in your Meta Business Suite, with no
				markup from us.
			</p>

			<WhatsAppTemplateDialog v-model="showNew" :presets="status.presets" @created="onCreated" />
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
	</SettingsPane>
</template>

<script setup>
import { computed, onBeforeUnmount, onMounted, ref } from "vue";
import { Badge, Button, confirmDialog, toast } from "frappe-ui";
import JvSpinner from "@/components/JvSpinner.vue";
import CountryPicker from "@/components/settings/CountryPicker.vue";
import KvRow from "@/components/settings/KvRow.vue";
import SettingsPane from "@/components/settings/SettingsPane.vue";
import WhatsAppTemplateDialog from "@/components/settings/WhatsAppTemplateDialog.vue";
import WhatsAppTestDialog from "@/components/settings/WhatsAppTestDialog.vue";
import WhatsAppMappingDialog from "@/components/settings/WhatsAppMappingDialog.vue";
import { keyOf, statusTheme } from "@/components/settings/whatsappTemplates";
import {
	whatsappConnect,
	whatsappDisconnect,
	whatsappRefreshTemplates,
	whatsappRetrySetup,
	whatsappSetCountryCode,
	whatsappStatus,
} from "@/api";
import { errMessage } from "@/lib/errors";

const POLL_MS = 3000;
const POLL_LIMIT_MS = 5 * 60 * 1000;
const RESUMABLE = ["Token Exchanged", "Subscribed", "Registered"];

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
const showNew = ref(false);
const testTemplate = ref(null);
const mappingTemplate = ref(null);
let timer = null;

const isActive = computed(() => status.value.accounts.some((a) => a.status === "Active"));
// A disconnected number stays on admin for the record, but is no longer this site's.
const accounts = computed(() => status.value.accounts.filter((a) => a.status !== "Disconnected"));

// Only the dialling code is stored, and some codes are shared. Show the main country for those.
const MAIN_COUNTRY = { 1: "United States", 7: "Russian Federation", 44: "United Kingdom", 61: "Australia" };
const countries = computed(() => status.value.country_codes || []);
const codeOf = (name) => countries.value.find((c) => c.country === name)?.code || "";

function countryFor(code) {
	if (!code) return "";
	const list = countries.value;
	return (list.find((c) => c.country === MAIN_COUNTRY[code]) || list.find((c) => c.code === code))?.country || "";
}

const isResumable = (s) => RESUMABLE.includes(s);
// Meta sends upper-case codes such as GREEN or TIER_1K.
const pretty = (s) => (s ? s.charAt(0) + s.slice(1).toLowerCase().replace(/_/g, " ") : "");
const limitLabel = (tier) => {
	const n = /^TIER_(\w+)$/.exec(tier || "")?.[1];
	if (!n) return pretty(tier);
	return n === "UNLIMITED" ? "No limit" : `${n} customers a day`;
};
const TEMPLATE_STATUS = { APPROVED: "Approved", PENDING: "In review", REJECTED: "Rejected", PAUSED: "Paused", DISABLED: "Disabled", IN_APPEAL: "In appeal" };
const FOR_LABEL = { Invoice: "For unpaid invoices", Reminder: "For past due invoices", Receipt: "For paid invoices" };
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
		error.value = errMessage(e, "Could not load WhatsApp.");
		// A failed poll keeps what is already on screen.
		if (!loaded.value) loadFailed.value = true;
	} finally {
		loading.value = false;
		loaded.value = true;
	}
}

async function connect() {
	connecting.value = true;
	try {
		const { connect_url } = await whatsappConnect();
		connectUrl.value = connect_url;
		window.open(connect_url, "jarvis-whatsapp-connect", "width=560,height=760");
		startPolling();
	} catch (e) {
		error.value = errMessage(e, "Could not start the connection.");
	} finally {
		connecting.value = false;
	}
}

// The Facebook window finishes on its own and closes. This page only watches for the result.
function startPolling() {
	stopPolling();
	waiting.value = true;
	const started = Date.now();
	timer = setInterval(async () => {
		await load();
		const done = status.value.accounts.some((a) => a.status === "Active");
		if (done || Date.now() - started > POLL_LIMIT_MS) {
			stopPolling();
			if (done) toast.success("WhatsApp connected");
		}
	}, POLL_MS);
}

function stopPolling() {
	if (timer) clearInterval(timer);
	timer = null;
	waiting.value = false;
}

async function retry(account) {
	busy.value = account.phone_number_id;
	try {
		await whatsappRetrySetup(account.phone_number_id);
		toast.success("WhatsApp connected");
	} catch (e) {
		error.value = errMessage(e, "Setup did not finish.");
	} finally {
		busy.value = "";
		await load();
	}
}

function confirmDisconnect(account) {
	confirmDialog({
		title: "Disconnect this number?",
		message: "You will no longer be able to send WhatsApp messages from Jarvis with it.",
		onConfirm: async ({ hideDialog }) => {
			try {
				await whatsappDisconnect(account.phone_number_id);
				hideDialog();
				await load();
			} catch (e) {
				error.value = errMessage(e, "Could not disconnect.");
			}
		},
	});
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
		toast.success(code ? `Default country set to ${chosen}` : "Default country removed");
	} catch (e) {
		country.value = previous;
		error.value = errMessage(e, "Could not save the default country.");
	}
}

async function refreshTemplates() {
	refreshing.value = true;
	try {
		const { templates } = await whatsappRefreshTemplates();
		status.value = { ...status.value, templates };
	} catch (e) {
		error.value = errMessage(e, "Could not refresh the templates.");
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
