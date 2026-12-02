<template>
	<div class="flex flex-col gap-3" data-saved-logins>
		<p class="text-p-sm text-ink-gray-5">
			Logins for websites this agent uses for you. Only you can see yours. The agent never
			sees a password.
		</p>
		<p v-if="!available" class="text-p-base text-ink-gray-7" data-logins-off>
			Saved logins are not switched on for this site yet.
		</p>
		<template v-else>
			<p v-if="loading" class="text-p-sm text-ink-gray-5">Loading…</p>
			<div v-else-if="rows.length" class="flex flex-col gap-1">
				<div
					v-for="r in rows"
					:key="r.name"
					data-login-row
					class="flex items-center gap-3 rounded-lg bg-surface-gray-1 px-3 py-2"
				>
					<span class="flex-1 truncate text-p-base text-ink-gray-8" data-login-line>{{
						rowLine(r)
					}}</span>
					<Button label="Replace" :data-replace="r.name" @click="openReplace(r)" />
					<Button label="Delete" :data-delete="r.name" @click="asking = r" />
				</div>
			</div>
			<p v-else class="text-p-sm text-ink-gray-5" data-logins-empty>No saved logins yet.</p>
			<div>
				<Button label="Add login" data-add-login @click="openAdd" />
			</div>
		</template>
		<ErrorMessage :message="error" />

		<SiteLoginDialog
			v-model="formOpen"
			:host="replacing ? replacing.host : ''"
			:presetUsername="replacing ? replacing.username : ''"
			:presetLabel="replacing ? replacing.label || '' : ''"
			:title="replacing ? `Replace the login for ${replacing.host}` : ''"
			@saved="load"
		/>
		<AgentConfirmDialog
			:modelValue="!!asking"
			title="Delete this login?"
			:message="asking ? `The saved login for ${asking.host} is removed.` : ''"
			confirm-label="Delete"
			@update:modelValue="(v) => !v && (asking = null)"
			@confirm="remove"
		/>
	</div>
</template>

<script setup>
// The Logins tab of the agent settings: the viewer's OWN saved site logins (never a password),
// each with Replace and Delete, and Add login. A login saves in its own popup, never with the
// settings' Save. The server lists the caller's rows only; a login is the person's, for every
// agent they use. While the site has saved logins off, only one line shows and nothing loads.
import { onMounted, ref } from "vue";
import { Button, ErrorMessage } from "frappe-ui";
import * as api from "@/api/agentsFramework";
import { errMessage } from "@/lib/errors";
import { formatDate } from "@/utils/datetime";
import AgentConfirmDialog from "./AgentConfirmDialog.vue";
import SiteLoginDialog from "./SiteLoginDialog.vue";

const props = defineProps({
	// the site offers the computer and saved logins are switched on
	available: { type: Boolean, default: false },
});

const rows = ref([]);
const loading = ref(false);
const error = ref("");
const formOpen = ref(false);
// the row a Replace is for; null = Add login
const replacing = ref(null);
const asking = ref(null);

function rowLine(r) {
	const parts = [r.host, r.username];
	if (r.created) parts.push(`Saved ${formatDate(r.created)}`);
	return parts.join(" · ");
}

function openAdd() {
	replacing.value = null;
	formOpen.value = true;
}

function openReplace(r) {
	replacing.value = r;
	formOpen.value = true;
}

async function load() {
	loading.value = true;
	try {
		rows.value = (await api.listSiteLogins()) || [];
		error.value = "";
	} catch (e) {
		error.value = errMessage(e);
	} finally {
		loading.value = false;
	}
}

async function remove() {
	const row = asking.value;
	asking.value = null;
	if (!row) return;
	try {
		await api.deleteSiteLogin(row.name);
		rows.value = rows.value.filter((r) => r.name !== row.name);
	} catch (e) {
		error.value = errMessage(e);
	}
}

onMounted(() => props.available && load());
</script>
