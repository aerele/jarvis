<template>
	<div class="flex flex-col gap-2" data-saved-logins>
		<h4 class="text-sm text-ink-gray-5">Saved logins</h4>
		<p v-if="loading" class="px-1 text-p-sm text-ink-gray-5">Loading…</p>
		<div
			v-if="rows.length"
			class="divide-y divide-outline-gray-1 rounded-xl bg-surface-gray-1"
		>
			<div
				v-for="r in rows"
				:key="r.name"
				data-login-row
				class="flex items-center gap-3 px-4 py-2"
			>
				<span class="min-w-0 flex-1 truncate text-p-base text-ink-gray-8">
					{{ rowLine(r) }}
				</span>
				<Button
					variant="ghost"
					icon="trash-2"
					:aria-label="`Delete the login for ${r.host}`"
					:data-delete="r.name"
					@click="asking = r"
				/>
			</div>
		</div>
		<p v-else-if="!loading" class="px-1 text-p-sm text-ink-gray-5">No saved logins.</p>
		<div>
			<Button label="Add a login" data-add-login @click="addOpen = true" />
		</div>
		<p class="text-p-sm text-ink-gray-5">
			Your saved logins work for all your agents and only for you.
		</p>
		<ErrorMessage :message="error" />

		<SiteLoginDialog v-model="addOpen" @saved="load" />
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
// The person's own saved site logins (never the password), with delete and Add a login.
import { onMounted, ref } from "vue";
import { Button, ErrorMessage } from "frappe-ui";
import * as api from "@/api/agentsFramework";
import { errMessage } from "@/lib/errors";
import { timeAgo } from "@/utils/datetime";
import AgentConfirmDialog from "./AgentConfirmDialog.vue";
import SiteLoginDialog from "./SiteLoginDialog.vue";

const rows = ref([]);
const loading = ref(true);
const error = ref("");
const addOpen = ref(false);
const asking = ref(null);

function rowLine(r) {
	const used = r.last_used ? `used ${timeAgo(r.last_used)}` : "not used yet";
	return [r.host, r.username, used].join(" · ");
}

async function load() {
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

onMounted(load);
</script>
