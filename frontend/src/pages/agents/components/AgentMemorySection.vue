<template>
	<div class="flex flex-col gap-3">
		<div v-if="error" class="flex items-center gap-3 text-sm text-ink-red-4">
			{{ error }}
			<Button label="Try again" @click="load" />
		</div>
		<template v-else>
			<p class="px-1 text-p-sm text-ink-gray-7">
				What it remembers about you. Only you see this.
			</p>
			<FormControl
				type="textarea"
				:rows="10"
				:disabled="loading"
				:modelValue="draft"
				@update:modelValue="(v) => (draft = v)"
			/>
			<div class="flex items-center justify-between gap-3">
				<span v-if="nearFull" class="text-p-sm text-ink-amber-3" data-memory-full
					>Almost full.</span
				>
				<span v-else />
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
// "What it remembers about you" in the agent settings: the viewer's own memory for this agent.
// View, edit and clear. It has its own Save and Clear (own endpoint), so a shared person,
// who cannot change the agent, can still manage it.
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
// the byte count shows only as a warning, from 90% of the limit
const nearFull = computed(() => {
	const max = Number(memory.value.max_bytes) || 0;
	return max > 0 && (Number(memory.value.bytes) || 0) >= max * 0.9;
});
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
