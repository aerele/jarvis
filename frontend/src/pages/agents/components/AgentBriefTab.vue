<template>
	<div class="flex flex-col gap-4 p-5">
		<div>
			<h2 class="text-lg font-medium text-ink-gray-9">Brief</h2>
			<p class="text-p-base text-ink-gray-6">What this agent does and how it answers.</p>
		</div>

		<template v-if="agent.can_edit">
			<FormControl
				type="textarea"
				:rows="10"
				:modelValue="draft"
				@update:modelValue="(v) => (draft = v)"
			/>
			<div class="flex items-center justify-between gap-3">
				<Switch
					label="Enabled"
					:modelValue="!!agent.enabled"
					:disabled="switching"
					@update:modelValue="toggle"
				/>
				<Button
					variant="solid"
					label="Save"
					:loading="saving"
					:disabled="!dirty"
					@click="save"
				/>
			</div>
		</template>
		<p v-else class="whitespace-pre-wrap text-p-base text-ink-gray-8">
			{{ agent.instructions }}
		</p>

		<div v-if="agent.is_owner" class="border-t pt-4">
			<Button variant="subtle" theme="red" label="Delete agent" @click="confirming = true" />
		</div>
		<AgentConfirmDialog
			v-model="confirming"
			:title="`Delete ${agent.agent_name}?`"
			message="Deletes the agent, its routines and their run history. This can't be undone."
			:loading="deleting"
			@confirm="confirmDelete"
		/>
	</div>
</template>

<script setup>
// Brief tab: the instructions, the enabled Switch and, for the owner, Delete agent. Read only for a person who
// may use the agent but does not own it.
import { computed, ref, watch } from "vue";
import { Button, FormControl, Switch, toast } from "frappe-ui";
import * as api from "@/api/agentsFramework";
import { errHtml } from "@/lib/errors";
import AgentConfirmDialog from "./AgentConfirmDialog.vue";

const props = defineProps({ agent: { type: Object, required: true } });
const emit = defineEmits(["updated", "deleted"]);

const draft = ref(props.agent.instructions || "");
const saving = ref(false);
const switching = ref(false);
const confirming = ref(false);
const deleting = ref(false);
const dirty = computed(() => draft.value !== (props.agent.instructions || ""));

// Another agent opens with its own brief. A new brief from the server replaces the text only
// while it is clean, so a flip of Enabled (or any other save) never discards what is being typed.
watch(
	() => props.agent.name,
	() => (draft.value = props.agent.instructions || "")
);
watch(
	() => props.agent.instructions,
	(fresh, old) => {
		if (draft.value === (old || "")) draft.value = fresh || "";
	}
);

async function save() {
	saving.value = true;
	try {
		const res = await api.updateAgent(props.agent.name, { instructions: draft.value });
		emit("updated", { ...props.agent, ...res });
		toast.success("Saved.");
	} catch (e) {
		toast.error(errHtml(e));
	} finally {
		saving.value = false;
	}
}

async function confirmDelete() {
	deleting.value = true;
	try {
		await api.deleteAgent(props.agent.name);
		confirming.value = false;
		emit("deleted", props.agent.name);
	} catch (e) {
		toast.error(errHtml(e));
	} finally {
		deleting.value = false;
	}
}

async function toggle(on) {
	switching.value = true;
	try {
		const res = await api.updateAgent(props.agent.name, { enabled: on ? 1 : 0 });
		emit("updated", { ...props.agent, ...res });
	} catch (e) {
		toast.error(errHtml(e));
	} finally {
		switching.value = false;
	}
}
</script>
