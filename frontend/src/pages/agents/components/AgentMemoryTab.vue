<template>
	<div class="flex flex-col gap-4 p-5">
		<div>
			<h2 class="text-lg font-medium text-ink-gray-9">Memories</h2>
			<p class="text-p-base text-ink-gray-6">What this agent remembers about you.</p>
		</div>
		<div v-if="error" class="flex items-center gap-3 text-sm text-ink-red-4">
			{{ error }}
			<Button label="Try again" @click="load" />
		</div>
		<template v-else>
			<FormControl
				type="textarea"
				:rows="10"
				:disabled="loading"
				:modelValue="draft"
				@update:modelValue="(v) => (draft = v)"
			/>
			<div class="flex items-center justify-between gap-3">
				<span class="text-p-sm text-ink-gray-5">
					{{ memory.bytes || 0 }} of {{ memory.max_bytes || 0 }} bytes
				</span>
				<div class="flex gap-2">
					<Button
						label="Clear"
						:loading="busy === 'clear'"
						:disabled="!memory.content"
						@click="clear"
					/>
					<Button
						variant="solid"
						label="Save"
						:loading="busy === 'save'"
						:disabled="!dirty"
						@click="save"
					/>
				</div>
			</div>
		</template>
	</div>
</template>

<script setup>
// Memories tab: the viewer's own memory for this agent. View, edit and clear.
import { computed, onMounted, ref, watch } from "vue";
import { Button, FormControl, toast } from "frappe-ui";
import * as api from "@/api/agentsFramework";
import { errHtml, errMessage } from "@/lib/errors";

const props = defineProps({ agent: { type: Object, required: true } });

const memory = ref({ content: "", version: "", bytes: 0, max_bytes: 0 });
const draft = ref("");
const loading = ref(false);
const busy = ref("");
const error = ref("");
const dirty = computed(() => draft.value !== (memory.value.content || ""));

function apply(m) {
	memory.value = m || {};
	draft.value = (m && m.content) || "";
}

async function load() {
	loading.value = true;
	error.value = "";
	try {
		apply(await api.getMyMemory(props.agent.name));
	} catch (e) {
		error.value = errMessage(e);
	} finally {
		loading.value = false;
	}
}

async function save() {
	busy.value = "save";
	try {
		apply(await api.setMyMemory(props.agent.name, draft.value, memory.value.version));
		toast.success("Saved.");
	} catch (e) {
		toast.error(errHtml(e));
	} finally {
		busy.value = "";
	}
}

async function clear() {
	busy.value = "clear";
	try {
		apply(await api.clearMyMemory(props.agent.name));
		toast.success("Memory cleared.");
	} catch (e) {
		toast.error(errHtml(e));
	} finally {
		busy.value = "";
	}
}

onMounted(load);
watch(() => props.agent.name, load);
</script>
