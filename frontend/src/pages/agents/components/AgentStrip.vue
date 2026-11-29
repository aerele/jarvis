<template>
	<div data-agent-strip class="flex shrink-0 items-center gap-2 border-b px-5 py-2">
		<!-- The pills scroll; New agent stays pinned at the end, always in view. -->
		<div data-agent-scroll class="flex min-w-0 items-center gap-2 overflow-x-auto">
			<!-- A long name ends in an ellipsis; the Tooltip has the full name. -->
			<Tooltip v-for="a in agents" :key="a.name" :text="a.agent_name">
				<Button
					class="shrink-0 !rounded-full"
					:variant="a.name === selected ? 'subtle' : 'ghost'"
					:class="a.name === selected ? '!bg-surface-gray-3' : ''"
					:aria-pressed="a.name === selected ? 'true' : 'false'"
					:data-agent="a.name"
					@click="emit('select', a.name)"
				>
					<template #prefix>
						<span class="relative inline-flex">
							<AgentAvatar :avatar="a.avatar" size="sm" />
							<!-- A reply the person has not looked at yet. -->
							<span
								v-if="unread.includes(a.name)"
								data-unread
								role="img"
								aria-label="New reply"
								class="absolute -right-0.5 -top-0.5 size-2 rounded-full ring-2 ring-surface-white"
								:class="dotAccent(a) ? '' : 'bg-ink-gray-5'"
								:style="
									dotAccent(a) ? { backgroundColor: dotAccent(a) } : undefined
								"
							/>
						</span>
					</template>
					<span data-agent-label class="block max-w-[10rem] truncate">{{
						a.agent_name
					}}</span>
				</Button>
			</Tooltip>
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
import { agentAccent } from "@/lib/agentTheme";
import AgentAvatar from "./AgentAvatar.vue";

// The dot wears the agent's own accent; an agent with no preset colour gets a neutral dot.
const dotAccent = (a) => agentAccent(a.avatar && a.avatar.color);

defineProps({
	agents: { type: Array, default: () => [] },
	selected: { type: String, default: "" },
	// row names of the agents with a reply the person has not looked at
	unread: { type: Array, default: () => [] },
	disabled: { type: Boolean, default: false },
	disabledReason: { type: String, default: "" },
});
const emit = defineEmits(["select", "create"]);
</script>
