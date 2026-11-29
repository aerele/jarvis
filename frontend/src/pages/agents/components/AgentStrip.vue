<template>
	<div data-agent-strip class="flex shrink-0 items-center gap-2 border-b px-5 py-2">
		<!-- The pills scroll; New agent stays pinned at the end, always in view. -->
		<div data-agent-scroll class="flex min-w-0 items-center gap-2 overflow-x-auto">
			<Button
				v-for="a in agents"
				:key="a.name"
				class="shrink-0 !rounded-full"
				:variant="a.name === selected ? 'subtle' : 'ghost'"
				:class="a.name === selected ? '!bg-surface-gray-3' : ''"
				:label="a.agent_name"
				:aria-pressed="a.name === selected ? 'true' : 'false'"
				:data-agent="a.name"
				@click="emit('select', a.name)"
			>
				<template #prefix>
					<AgentAvatar :avatar="a.avatar" size="sm" />
				</template>
			</Button>
		</div>
		<Tooltip :text="disabledReason" :disabled="!disabled || !disabledReason">
			<Button
				class="shrink-0"
				variant="subtle"
				iconLeft="plus"
				label="New agent"
				:disabled="disabled"
				@click="emit('create')"
			/>
		</Tooltip>
	</div>
</template>

<script setup>
// The agents of the Agents page as one horizontal strip under the page header: a pill
// per agent and New agent at the end. The app sidebar stays the only side navigation.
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
