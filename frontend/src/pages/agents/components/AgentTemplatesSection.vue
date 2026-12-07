<template>
	<section class="flex flex-col gap-2" data-section="templates">
		<div v-if="!loaded" class="px-1 text-sm text-ink-gray-7">Loading…</div>
		<div v-else-if="error" class="flex items-center gap-3 px-1 text-sm text-ink-red-4">
			{{ error }}
			<Button label="Try again" @click="load" />
		</div>
		<div
			v-else-if="!rows.length"
			data-templates-empty
			class="rounded-xl bg-surface-gray-1 px-4 py-3 text-p-base text-ink-gray-7"
		>
			No templates yet. Open an agent's chat and say: save this agent as a template.
		</div>

		<div v-else class="divide-y divide-outline-gray-1 rounded-xl bg-surface-gray-1">
			<div
				v-for="t in rows"
				:key="t.name"
				:data-template="t.name"
				class="flex items-center gap-3 px-4 py-3"
			>
				<button
					type="button"
					data-open
					class="flex min-w-0 flex-1 flex-col text-left"
					@click="view(t)"
				>
					<span class="flex items-center gap-2">
						<span class="truncate text-base text-ink-gray-9">{{
							t.template_name
						}}</span>
						<span class="text-p-sm text-ink-gray-7">v{{ t.version }}</span>
						<Badge
							data-visibility
							variant="subtle"
							theme="gray"
							:label="t.visibility === 'Shared' ? 'Shared' : 'Only you'"
						/>
					</span>
					<span v-if="t.summary" class="truncate text-p-sm text-ink-gray-7">
						{{ t.summary }}
					</span>
					<span
						v-if="!t.mine && t.by"
						data-by
						class="truncate text-p-sm text-ink-gray-7"
					>
						by {{ t.by }}
					</span>
				</button>
				<Dropdown placement="right" :options="menu(t)">
					<Button
						variant="ghost"
						icon="more-horizontal"
						label="More"
						:loading="busy === t.name"
					/>
				</Dropdown>
			</div>
		</div>

		<TemplateDialog v-model="viewOpen" :template="viewing" @use="use" @share="share" />
		<TemplateShareDialog v-model="shareOpen" :template="sharing" @saved="onShared" />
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
	</section>
</template>

<script setup>
// The Templates list of the Agents page: the person's own templates first, then the ones shared
// with them. A row opens the read view (TemplateDialog); its menu holds Use, and for the owner
// Share and Delete (asks first), and Export and Remove when the card says the person may
// (may_export, may_remove: the server's own answers, nothing is guessed from roles here).
// Use never makes anything: it hands one sentence to the main chat's composer and opens it.
// It never sends the sentence.
import { computed, onMounted, ref } from "vue";
import { useRouter } from "vue-router";
import { Badge, Button, Dropdown, toast } from "frappe-ui";
import * as api from "@/api/agentsFramework";
import { setChatPrefill } from "@/composables/chatPrefill";
import { errHtml, errMessage } from "@/lib/errors";
import AgentConfirmDialog from "./AgentConfirmDialog.vue";
import TemplateDialog from "./TemplateDialog.vue";
import TemplateShareDialog from "./TemplateShareDialog.vue";

const router = useRouter();
const templates = ref([]);
// the first read only: a later read never shows "Loading…"
const loaded = ref(false);
const error = ref("");
const busy = ref("");
const viewOpen = ref(false);
const viewing = ref(null);
const shareOpen = ref(false);
const sharing = ref(null);
const deleting = ref(null);
const removing = ref(null);

// Mine first, then shared with me; the server's order is kept inside each group.
const rows = computed(() => [
	...templates.value.filter((t) => t.mine),
	...templates.value.filter((t) => !t.mine),
]);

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

function view(t) {
	viewing.value = t;
	viewOpen.value = true;
}

function use(t) {
	viewOpen.value = false;
	setChatPrefill({ text: `Make me an agent from the template ${t.template_name}.` });
	router.push({ name: "Chat" });
}

function share(t) {
	viewOpen.value = false;
	sharing.value = t;
	shareOpen.value = true;
}

// The saved view carries the new visibility; the row follows it.
function onShared(res) {
	if (!res) return;
	templates.value = templates.value.map((t) =>
		t.name === res.name ? { ...t, visibility: res.visibility } : t
	);
}

async function confirmDelete() {
	const t = deleting.value;
	if (!t) return;
	deleting.value = null;
	await drop(t, () => api.deleteTemplate(t.name));
}

async function confirmRemove() {
	const t = removing.value;
	if (!t) return;
	removing.value = null;
	await drop(t, () => api.removeTemplate(t.name));
}

// The row goes at once; it comes back with the server's sentence when the call is refused.
async function drop(t, call) {
	const before = templates.value;
	templates.value = before.filter((x) => x.name !== t.name);
	try {
		await call();
	} catch (e) {
		templates.value = before;
		toast.error(errHtml(e));
	}
}

// The portable form is saved as a file named after the template. A refusal is the server's sentence.
async function exportIt(t) {
	busy.value = t.name;
	try {
		const data = await api.exportTemplate(t.name);
		const blob = new Blob([JSON.stringify(data, null, 2)], { type: "application/json" });
		const url = URL.createObjectURL(blob);
		const a = document.createElement("a");
		a.href = url;
		a.download = `${data.template_id || t.template_id || "template"}.json`;
		document.body.appendChild(a);
		a.click();
		a.remove();
		URL.revokeObjectURL(url);
	} catch (e) {
		toast.error(errHtml(e));
	} finally {
		busy.value = "";
	}
}

function menu(t) {
	return [
		{ label: "Use", icon: "play", onClick: () => use(t) },
		...(t.mine ? [{ label: "Share", icon: "users", onClick: () => share(t) }] : []),
		...(t.may_export
			? [{ label: "Export", icon: "download", onClick: () => exportIt(t) }]
			: []),
		...(t.mine
			? [
					{
						label: "Delete",
						icon: "trash-2",
						theme: "red",
						onClick: () => (deleting.value = t),
					},
			  ]
			: []),
		...(!t.mine && t.may_remove
			? [
					{
						label: "Remove",
						icon: "trash-2",
						theme: "red",
						onClick: () => (removing.value = t),
					},
			  ]
			: []),
	];
}

onMounted(load);
</script>
