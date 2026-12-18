<template>
	<div class="flex h-full flex-col overflow-hidden">
		<LayoutHeader>
			<template #left-header>
				<Breadcrumbs
					:items="[
						{ label: 'Agents', route: { name: 'AgentsList' } },
						{ label: 'Templates', route: { name: 'AgentsTemplates' } },
					]"
				/>
			</template>
			<template #right-header>
				<Button variant="subtle" label="Save an agent as template" @click="saveHint" />
			</template>
		</LayoutHeader>
		<div class="min-h-0 flex-1 overflow-y-auto px-6 py-7 sm:px-14">
			<div class="mx-auto flex max-w-6xl flex-col gap-5">
				<div class="flex flex-col gap-1">
					<h1 class="text-2xl font-semibold text-ink-gray-9">Templates</h1>
					<p class="text-p-base text-ink-gray-7">Start a new agent from a ready-made job.</p>
				</div>

				<div class="flex flex-wrap items-center justify-between gap-3">
					<TabButtons v-model="filter" :buttons="FILTERS" data-filter />
					<div class="w-full sm:w-64">
						<FormControl
							v-model="query"
							type="text"
							placeholder="Search templates"
							data-search
						>
							<template #prefix>
								<FeatherIcon name="search" class="size-3.5 text-ink-gray-5" />
							</template>
						</FormControl>
					</div>
				</div>

				<div v-if="!loaded" class="text-sm text-ink-gray-7">Loading…</div>
				<div v-else-if="error" class="flex items-center gap-3 text-sm text-ink-red-4">
					{{ error }}
					<Button label="Try again" @click="load" />
				</div>
				<div
					v-else-if="!shown.length"
					class="flex flex-col items-center gap-2 py-16 text-center"
					data-empty
				>
					<template v-if="query.trim()">
						<FeatherIcon name="search" class="size-8 text-ink-gray-4" />
						<div class="text-lg font-semibold text-ink-gray-9">
							No templates match "{{ query.trim() }}"
						</div>
						<p class="text-p-base text-ink-gray-7">
							Try another word, or start a blank agent.
						</p>
						<Button variant="subtle" label="Clear search" @click="query = ''" />
					</template>
					<template v-else-if="filter === 'company'">
						<FeatherIcon name="layers" class="size-8 text-ink-gray-4" />
						<div class="text-lg font-semibold text-ink-gray-9">
							No company templates yet
						</div>
						<p class="text-p-base text-ink-gray-7">
							Save one of your agents as a template, then share it with your team.
						</p>
						<Button variant="subtle" label="Save an agent as template" @click="saveHint" />
					</template>
					<template v-else>
						<FeatherIcon name="layers" class="size-8 text-ink-gray-4" />
						<div class="text-lg font-semibold text-ink-gray-9">No templates yet</div>
						<p class="text-p-base text-ink-gray-7">Start a blank agent from Agents.</p>
					</template>
				</div>
				<div v-else class="grid grid-cols-1 gap-4 md:grid-cols-2 xl:grid-cols-3" data-grid>
					<TemplateCard
						v-for="t in shown"
						:key="t.name"
						:template="t"
						@open="openDetail"
						@use="use"
						@share="share"
						@rename="startRename"
						@delete="deleting = $event"
						@remove="removing = $event"
					/>
				</div>
			</div>
		</div>

		<AgentSetupDialog
			v-if="making"
			v-model="makeOpen"
			door="page"
			:template="making"
			@created="onCreated"
		/>
		<TemplateShareDialog v-model="shareOpen" :template="sharing" @saved="onShared" />
		<Dialog v-model="renameOpen" :options="{ title: 'Edit name', size: 'sm' }">
			<template #body-content>
				<FormControl v-model="newName" type="text" label="Name" data-rename-input />
				<ErrorMessage class="mt-2" :message="renameError" />
			</template>
			<template #actions>
				<div class="flex justify-end gap-2">
					<Button label="Cancel" @click="renameOpen = false" />
					<Button
						variant="solid"
						label="Save"
						data-rename-save
						:loading="renaming"
						:disabled="!newName.trim()"
						@click="saveRename"
					/>
				</div>
			</template>
		</Dialog>
		<AgentConfirmDialog
			:modelValue="!!deleting"
			:title="deleting ? `Delete ${deleting.template_name}?` : ''"
			message="Deletes this template and who it is shared with. Agents already made from it stay as they are. This can't be undone."
			@update:modelValue="(v) => !v && (deleting = null)"
			@confirm="confirmDelete"
		/>
		<AgentConfirmDialog
			:modelValue="!!removing"
			:title="removing ? `Remove ${removing.template_name}?` : ''"
			message="Removes this template for everyone, its owner too. Agents already made from it stay as they are. This can't be undone."
			confirmLabel="Remove"
			@update:modelValue="(v) => !v && (removing = null)"
			@confirm="confirmRemove"
		/>
	</div>
</template>

<script setup>
// /agents/templates: one page of templates. Ready-made ones, then your company's (yours and
// shared with you), as one card grid with a pill row and search. Use goes straight to New agent
// with the template picked; a click on the card opens /agents/templates/:id.
import { computed, onMounted, ref } from "vue";
import { useRouter } from "vue-router";
import {
	Breadcrumbs,
	Button,
	Dialog,
	ErrorMessage,
	FeatherIcon,
	FormControl,
	TabButtons,
	toast,
} from "frappe-ui";
import * as api from "@/api/agentsFramework";
import LayoutHeader from "@/components/LayoutHeader.vue";
import { errHtml, errMessage } from "@/lib/errors";
import { fresh } from "@/lib/agentPractice";
import { filterTemplates } from "@/lib/templateCards";
import AgentConfirmDialog from "./components/AgentConfirmDialog.vue";
import AgentSetupDialog from "./components/AgentSetupDialog.vue";
import TemplateCard from "./components/TemplateCard.vue";
import TemplateShareDialog from "./components/TemplateShareDialog.vue";

const router = useRouter();
const FILTERS = [
	{ label: "All", value: "all" },
	{ label: "Ready-made", value: "ready" },
	{ label: "Your company", value: "company" },
];
const filter = ref("all");
const query = ref("");
const templates = ref([]);
const loaded = ref(false);
const error = ref("");
const making = ref(null);
const makeOpen = ref(false);
const sharing = ref(null);
const shareOpen = ref(false);
const deleting = ref(null);
const removing = ref(null);
const renameOpen = ref(false);
const renaming = ref(false);
const renameError = ref("");
const renameTarget = ref(null);
const newName = ref("");

const shown = computed(() => filterTemplates(templates.value, filter.value, query.value));

async function load() {
	try {
		templates.value = (await api.listTemplates()) || [];
		error.value = "";
	} catch (e) {
		error.value = errMessage(e);
	} finally {
		loaded.value = true;
	}
}

const openDetail = (t) => router.push({ name: "AgentsTemplateDetail", params: { id: t.name } });

function use(t) {
	making.value = { id: t.template_id, name: t.template_name };
	makeOpen.value = true;
}

// The new agent is made: its page opens (a draft starts with its practice).
function onCreated(name) {
	fresh.name = name;
	router.push({ name: "AgentsList", query: { agent: name } });
}

function share(t) {
	sharing.value = t;
	shareOpen.value = true;
}
function onShared(res) {
	if (!res) return;
	templates.value = templates.value.map((t) =>
		t.name === res.name ? { ...t, visibility: res.visibility } : t
	);
}

function startRename(t) {
	renameTarget.value = t;
	newName.value = t.template_name;
	renameError.value = "";
	renameOpen.value = true;
}
async function saveRename() {
	const t = renameTarget.value;
	renaming.value = true;
	renameError.value = "";
	try {
		const res = await api.renameTemplate(t.name, newName.value);
		const name = res?.template_name || newName.value.trim();
		templates.value = templates.value.map((x) =>
			x.name === t.name ? { ...x, template_name: name } : x
		);
		renameOpen.value = false;
	} catch (e) {
		renameError.value = errMessage(e);
	} finally {
		renaming.value = false;
	}
}

const confirmDelete = () => drop(deleting, api.deleteTemplate);
const confirmRemove = () => drop(removing, api.removeTemplate);

// The card goes at once; it comes back with the server's sentence when the call is refused.
async function drop(slot, call) {
	const t = slot.value;
	if (!t) return;
	slot.value = null;
	const before = templates.value;
	templates.value = before.filter((x) => x.name !== t.name);
	try {
		await call(t.name);
	} catch (e) {
		templates.value = before;
		toast.error(errHtml(e));
	}
}

// A template is saved from the agent's own chat.
function saveHint() {
	toast.info("Open an agent's chat and say: save this agent as a template.");
	router.push({ name: "AgentsList" });
}

onMounted(load);
</script>
