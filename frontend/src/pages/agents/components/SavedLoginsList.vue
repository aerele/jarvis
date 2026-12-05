<template>
	<div class="flex flex-col gap-4" data-saved-logins>
		<p class="px-1 text-p-sm text-ink-gray-7">
			Logins this agent may use for you. Only you can see yours. The agent never sees a
			password.
		</p>
		<p v-if="!available" class="text-p-base text-ink-gray-7" data-logins-off>
			Saved logins are not switched on for this site yet.
		</p>
		<template v-else>
			<p v-if="loading" class="px-1 text-p-sm text-ink-gray-7">Loading…</p>
			<div v-else class="divide-y divide-outline-gray-1 rounded-xl bg-surface-gray-2">
				<template v-if="allowed.length">
					<div v-for="r in allowed" :key="r.name" data-login-row class="px-4 py-3">
						<div class="flex items-center gap-3">
							<FeatherIcon name="key" class="size-4 shrink-0 text-ink-gray-7" />
							<div class="min-w-0 flex-1">
								<div class="truncate text-base text-ink-gray-9" data-login-line>
									{{ rowLine(r) }}
								</div>
								<div
									v-if="r.no_ask"
									class="text-p-sm text-ink-gray-7"
									:data-no-ask="r.name"
								>
									Signs in without asking.
									<Button
										variant="ghost"
										label="Ask first"
										:data-ask-first="r.name"
										@click="askFirst(r)"
									/>
								</div>
							</div>
							<Button
								label="Replace"
								:data-replace="r.name"
								@click="openReplace(r)"
							/>
							<Button label="Delete" :data-delete="r.name" @click="asking = r" />
						</div>
					</div>
				</template>
				<div v-else class="flex items-center gap-3 px-4 py-3" data-logins-empty>
					<FeatherIcon name="key" class="size-4 shrink-0 text-ink-gray-7" />
					<div class="min-w-0 flex-1">
						<div class="text-base text-ink-gray-9">No saved logins yet</div>
						<div class="text-p-sm text-ink-gray-7">
							Add one, or the agent asks you when a site needs it.
						</div>
					</div>
				</div>
				<div class="px-2 py-1">
					<Button
						variant="ghost"
						label="Add login"
						iconLeft="plus"
						data-add-login
						@click="openAdd"
					/>
				</div>
			</div>
			<div v-if="others.length" class="flex flex-col gap-2" data-other-logins>
				<span class="px-1 text-sm text-ink-gray-7">Your other saved logins</span>
				<div class="divide-y divide-outline-gray-1 rounded-xl bg-surface-gray-2">
					<div
						v-for="r in others"
						:key="r.name"
						data-other-row
						class="flex items-center gap-3 px-4 py-3"
					>
						<FeatherIcon name="key" class="size-4 shrink-0 text-ink-gray-7" />
						<span class="min-w-0 flex-1 truncate text-base text-ink-gray-9">{{
							rowLine(r)
						}}</span>
						<Button
							label="Use for this agent"
							:data-allow="r.name"
							@click="allowing = r"
						/>
					</div>
				</div>
			</div>
		</template>
		<ErrorMessage :message="error" />

		<SiteLoginDialog
			v-model="formOpen"
			:agent="agent"
			:host="replacing ? replacing.host : ''"
			:presetUsername="replacing ? replacing.username : ''"
			:presetLabel="replacing ? replacing.label || '' : ''"
			:title="replacing ? `Replace the login for ${replacing.host}` : ''"
			@saved="load"
		/>
		<AgentConfirmDialog
			:modelValue="!!asking"
			title="Delete this login?"
			:message="
				asking ? `The saved login for ${asking.host} is removed for all your agents.` : ''
			"
			confirm-label="Delete"
			@update:modelValue="(v) => !v && (asking = null)"
			@confirm="remove"
		/>
		<Dialog
			:modelValue="!!allowing"
			:options="{
				title: allowing ? `Use my saved login for ${allowing.host}?` : '',
				size: 'sm',
			}"
			@update:modelValue="(v) => !v && (allowing = null)"
		>
			<template #body-content>
				<p class="text-p-base text-ink-gray-6" data-allow-message>
					{{
						allowing
							? `This agent may then sign in to ${allowing.host} as ${allowing.username}. It asks you each time.`
							: ""
					}}
				</p>
			</template>
			<template #actions>
				<div class="flex justify-end gap-2">
					<Button label="Cancel" @click="allowing = null" />
					<Button variant="solid" label="Use" data-allow-confirm @click="allow" />
				</div>
			</template>
		</Dialog>
	</div>
</template>

<script setup>
// The Logins tab of the agent settings: the viewer's OWN saved site logins (never a password)
// that THIS agent may use, each with Replace and Delete (and "Ask first" when the person told it
// not to ask), Add login (allowed for this agent only), and the viewer's other saved logins with
// "Use for this agent" (a confirm here, never from the chat). A login saves in its own popup,
// never with the settings' Save. While the site has saved logins off, one line shows and nothing
// loads.
import { computed, onMounted, ref } from "vue";
import { Button, Dialog, ErrorMessage, FeatherIcon } from "frappe-ui";
import * as api from "@/api/agentsFramework";
import { errMessage } from "@/lib/errors";
import { formatDate } from "@/utils/datetime";
import AgentConfirmDialog from "./AgentConfirmDialog.vue";
import SiteLoginDialog from "./SiteLoginDialog.vue";

const props = defineProps({
	// the agent (name) whose logins these are
	agent: { type: String, default: "" },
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
const allowing = ref(null);

const allowed = computed(() => rows.value.filter((r) => r.allowed));
const others = computed(() => rows.value.filter((r) => !r.allowed));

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

function replaceRow(row) {
	rows.value = rows.value.map((r) => (r.name === row.name ? { ...r, ...row } : r));
}

async function load() {
	loading.value = true;
	try {
		rows.value = (await api.listSiteLogins(props.agent)) || [];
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

async function allow() {
	const row = allowing.value;
	allowing.value = null;
	if (!row) return;
	try {
		replaceRow(await api.allowSiteLogin(props.agent, row.name));
	} catch (e) {
		error.value = errMessage(e);
	}
}

async function askFirst(row) {
	try {
		replaceRow(await api.askBeforeSignIn(props.agent, row.name));
	} catch (e) {
		error.value = errMessage(e);
	}
}

onMounted(() => props.available && load());
</script>
