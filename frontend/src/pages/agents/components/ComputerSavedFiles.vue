<template>
	<div class="flex flex-col gap-1" data-saved>
		<p v-if="loading" class="px-1 text-p-sm text-ink-gray-5">Loading…</p>
		<ErrorMessage :message="error" />
		<p v-if="!loading && !error && !files.length" class="px-1 text-p-sm text-ink-gray-5">
			Nothing kept yet.
		</p>
		<div
			v-if="files.length"
			class="divide-y divide-outline-gray-1 rounded-xl bg-surface-gray-1"
		>
			<div
				v-for="f in files"
				:key="f.name"
				data-saved-row
				class="flex items-center gap-3 px-4 py-2"
			>
				<div class="min-w-0 flex-1">
					<div class="truncate text-p-base text-ink-gray-8" :title="f.path">
						{{ f.path }}
					</div>
					<div class="truncate text-p-sm text-ink-gray-5">
						{{ fileSize(f.size) }} · {{ timeAgo(f.saved_at) }}
					</div>
				</div>
				<Button
					v-if="f.file_url"
					variant="ghost"
					label="Download"
					data-download
					@click="download(f)"
				/>
				<Button
					variant="ghost"
					label="Delete"
					data-delete
					:disabled="!!busy"
					@click="pending = f"
				/>
			</div>
		</div>
		<p v-if="more" class="px-1 text-p-sm text-ink-gray-5">And {{ more }} more.</p>
		<AgentConfirmDialog
			:model-value="!!pending"
			title="Delete this file?"
			:message="pending ? `${pending.path} is deleted from the kept work folder.` : ''"
			confirm-label="Delete"
			:loading="busy === 'delete'"
			@update:model-value="(v) => !v && (pending = null)"
			@confirm="remove"
		/>
	</div>
</template>

<script setup>
// The person's own kept work folder with this agent (Amendments 30), newest first. Each file is
// a private File of theirs: Download opens it, Delete removes it from the kept folder.
import { onMounted, ref } from "vue";
import { Button, ErrorMessage } from "frappe-ui";
import * as api from "@/api/agentsFramework";
import { errMessage } from "@/lib/errors";
import { timeAgo } from "@/utils/datetime";
import AgentConfirmDialog from "./AgentConfirmDialog.vue";

const props = defineProps({ agent: { type: String, required: true } });
const files = ref([]);
const more = ref(0);
const loading = ref(true);
const error = ref("");
const busy = ref("");
const pending = ref(null);

function show(data) {
	files.value = (data && data.files) || [];
	more.value = Math.max(0, ((data && data.count) || 0) - files.value.length);
}

function fileSize(bytes) {
	const n = Number(bytes) || 0;
	if (n < 1024) return `${n} B`;
	if (n < 1024 * 1024) return `${Math.round(n / 1024)} KB`;
	return `${(n / (1024 * 1024)).toFixed(1)} MB`;
}

function download(f) {
	window.open(f.file_url, "_blank", "noopener");
}

async function remove() {
	const target = pending.value;
	if (!target) return;
	busy.value = "delete";
	error.value = "";
	try {
		show(await api.deleteSavedFile(props.agent, target.name));
		pending.value = null;
	} catch (e) {
		error.value = errMessage(e);
	} finally {
		busy.value = "";
	}
}

onMounted(async () => {
	try {
		show(await api.listSavedFiles(props.agent));
	} catch (e) {
		error.value = errMessage(e);
	} finally {
		loading.value = false;
	}
});
</script>
