<template>
	<SettingsPane
		title="WhatsApp"
		description="Send invoices and payment reminders to customers on WhatsApp."
		:error="error"
	>
		<div v-if="loading && !loaded" class="grid place-items-center py-10">
			<JvSpinner />
		</div>

		<div v-else-if="!status.available" class="text-base text-ink-gray-6">
			WhatsApp isn't set up on this Jarvis server yet. Contact Jarvis support.
		</div>

		<div v-else class="flex flex-col gap-7">
			<section v-if="!status.accounts.length" class="flex flex-col items-start gap-3">
				<p class="max-w-md text-p-sm text-ink-gray-6">
					Connect a WhatsApp Business number. You sign in with Facebook in a new window and
					pick or create your WhatsApp Business account there.
				</p>
				<Button variant="solid" label="Connect WhatsApp" :loading="connecting" @click="connect" />
			</section>

			<section v-for="account in status.accounts" :key="account.phone_number_id" class="flex flex-col gap-2">
				<div class="flex items-center justify-between gap-4">
					<div class="flex flex-col">
						<span class="text-base font-medium text-ink-gray-8">
							{{ account.display_phone_number || account.phone_number_id }}
						</span>
						<span class="text-sm text-ink-gray-6">{{ account.verified_name }}</span>
					</div>
					<Badge :label="account.status" :theme="theme(account.status)" />
				</div>
				<p v-if="account.last_error" class="text-sm text-ink-red-4">{{ account.last_error }}</p>
				<KvRow v-if="account.quality_rating" label="Quality" :value="account.quality_rating" />
				<KvRow v-if="account.messaging_limit_tier" label="Daily limit" :value="account.messaging_limit_tier" />
				<div class="flex gap-2 pt-1">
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
						v-if="account.status !== 'Disconnected'"
						variant="ghost"
						theme="red"
						label="Disconnect"
						@click="confirmDisconnect(account)"
					/>
				</div>
			</section>

			<p v-if="waiting" class="text-sm text-ink-gray-6">
				Waiting for you to finish in the Facebook window…
				<a v-if="connectUrl" :href="connectUrl" target="_blank" rel="noopener" class="underline">
					Open it again
				</a>
			</p>

			<section class="flex flex-col gap-2">
				<h3 class="text-base font-medium text-ink-gray-8">Phone numbers without a country code</h3>
				<div class="flex max-w-xs items-end gap-2">
					<FormControl v-model="countryCode" type="text" placeholder="91" label="Default country code" />
					<Button variant="subtle" label="Save" @click="saveCountryCode" />
				</div>
			</section>

			<section v-if="isActive" class="flex flex-col gap-2">
				<div class="flex items-center justify-between gap-4">
					<h3 class="text-base font-medium text-ink-gray-8">Message templates</h3>
					<div class="flex gap-2">
						<Button variant="ghost" label="Refresh" :loading="refreshing" @click="refreshTemplates" />
						<Button variant="subtle" label="New template" @click="showNew = true" />
					</div>
				</div>
				<p class="max-w-md text-sm text-ink-gray-6">
					Meta must approve a template before you can send it, usually within minutes.
					Send a test to your own number to see how it looks.
				</p>
				<p v-if="!status.templates.length" class="text-sm text-ink-gray-6">No templates yet.</p>
				<div v-for="t in status.templates" :key="keyOf(t)" class="flex flex-col gap-0.5 py-1.5">
					<div class="flex items-center justify-between gap-4">
						<span class="text-sm text-ink-gray-8">
							{{ t.name }} <span class="text-ink-gray-5">({{ t.language }})</span>
						</span>
						<span class="flex items-center gap-2">
							<span class="text-xs text-ink-gray-5">{{ t.category }}</span>
							<Badge :label="t.status" :theme="statusTheme(t.status)" />
							<Button
								v-if="t.status === 'APPROVED'"
								variant="ghost"
								label="Send test"
								@click="testTemplate = t"
							/>
						</span>
					</div>
					<p v-if="t.reason" class="text-xs text-ink-red-4">{{ t.reason }}</p>
				</div>
			</section>

			<WhatsAppTemplateDialog v-model="showNew" :presets="status.presets" @created="onCreated" />
			<WhatsAppTestDialog
				:model-value="!!testTemplate"
				:template="testTemplate"
				@update:model-value="(v) => !v && (testTemplate = null)"
			/>

			<p class="max-w-md text-sm text-ink-gray-6">
				WhatsApp charges for template messages. Meta bills you directly, with no markup from us.
				Add a payment method in Meta Business Suite before you send.
			</p>
		</div>
	</SettingsPane>
</template>

<script setup>
import { computed, onBeforeUnmount, onMounted, ref } from "vue";
import { Badge, Button, FormControl, confirmDialog, toast } from "frappe-ui";
import JvSpinner from "@/components/JvSpinner.vue";
import KvRow from "@/components/settings/KvRow.vue";
import SettingsPane from "@/components/settings/SettingsPane.vue";
import WhatsAppTemplateDialog from "@/components/settings/WhatsAppTemplateDialog.vue";
import WhatsAppTestDialog from "@/components/settings/WhatsAppTestDialog.vue";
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
const error = ref("");
const connecting = ref(false);
const waiting = ref(false);
const connectUrl = ref("");
const busy = ref("");
const countryCode = ref("");
const refreshing = ref(false);
const showNew = ref(false);
const testTemplate = ref(null);
let timer = null;

const isActive = computed(() => status.value.accounts.some((a) => a.status === "Active"));

const isResumable = (s) => RESUMABLE.includes(s);
const needsReconnect = (s) => s === "Token Invalid" || s === "Disconnected" || s === "Failed";
const theme = (s) => (s === "Active" ? "green" : isResumable(s) ? "orange" : "red");

async function load() {
	loading.value = true;
	try {
		status.value = await whatsappStatus();
		countryCode.value = status.value.default_country_code || "";
		error.value = "";
	} catch (e) {
		error.value = errMessage(e, "Could not load WhatsApp.");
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

async function saveCountryCode() {
	try {
		const { default_country_code } = await whatsappSetCountryCode(countryCode.value);
		countryCode.value = default_country_code;
		toast.success("Saved");
	} catch (e) {
		error.value = errMessage(e, "Could not save.");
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
