<template>
	<div class="flex w-16 shrink-0 flex-col items-center gap-2 overflow-y-auto border-r py-3">
		<Tooltip v-for="a in agents" :key="a.name" :text="a.agent_name" placement="right">
			<Button
				variant="ghost"
				class="!size-11 !rounded-lg"
				:class="a.name === selected ? '!bg-surface-gray-3' : ''"
				:aria-label="a.agent_name"
				:aria-pressed="a.name === selected"
				:data-agent="a.name"
				@click="emit('select', a.name)"
			>
				<AgentAvatar :avatar="a.avatar" :name="a.agent_name" />
			</Button>
		</Tooltip>
		<Tooltip :text="disabled && disabledReason ? disabledReason : 'New agent'" placement="right">
			<Button
				variant="subtle"
				icon="plus"
				class="!size-9"
				aria-label="New agent"
				:disabled="disabled"
				@click="emit('create')"
			/>
		</Tooltip>
	</div>
</template>

<script setup>
// The agent list column of the Agents page: one avatar per agent and a plus button.
// A list pane inside the page, not a navigation rail (the app shell owns that).
import { Button, Tooltip } from "frappe-ui";
import AgentAvatar from "./AgentAvatar.vue";

defineProps({
	agents: { type: Array, default: () => [] },
	selected: { type: String, default: "" },
	disabled: { type: Boolean, default: false },
	disabledReason: { type: String, default: "" },
});
const emit = defineEmits(["select", "create"]);
</script>
