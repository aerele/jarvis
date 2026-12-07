<template>
	<div data-agent-strip class="flex shrink-0 items-center gap-2 border-b px-5 py-2">
		<!-- Faces only: every agent is its face, the selected one also shows its name. The row
		     scrolls; New agent stays pinned at the end, always in view. -->
		<div data-agent-scroll class="flex min-w-0 items-center gap-1 overflow-x-auto">
			<template v-for="a in agents" :key="a.name">
				<Button
					v-if="a.name === selected"
					class="shrink-0 !rounded-full"
					variant="ghost"
					aria-pressed="true"
					:data-agent="a.name"
					:style="pickedStyle(a)"
					@click="emit('select', a.name)"
				>
					<template #prefix>
						<span class="relative inline-flex">
							<AgentAvatar :avatar="a.avatar" size="sm" :sleeping="off(a)" />
							<span v-if="unread.includes(a.name)" data-unread v-bind="DOT" />
						</span>
					</template>
					<span
						data-agent-label
						class="block max-w-[10rem] truncate font-medium text-ink-gray-9"
						>{{ a.agent_name }}</span
					>
					<Badge
						v-if="a.draft && a.is_owner"
						data-draft-badge
						variant="subtle"
						theme="orange"
						label="Draft"
					/>
				</Button>
				<Tooltip
					v-else
					:text="
						off(a)
							? `${a.agent_name} (off)`
							: a.draft && a.is_owner
							? `${a.agent_name} (draft)`
							: a.agent_name
					"
				>
					<Button
						class="relative !size-8 shrink-0 !rounded-full !p-0"
						:class="off(a) ? 'opacity-60' : ''"
						variant="ghost"
						aria-pressed="false"
						:aria-label="a.agent_name"
						:data-agent="a.name"
						@click="emit('select', a.name)"
					>
						<span class="relative inline-flex">
							<AgentAvatar :avatar="a.avatar" size="chat" :sleeping="off(a)" />
							<span v-if="unread.includes(a.name)" data-unread v-bind="DOT" />
						</span>
					</Button>
				</Tooltip>
			</template>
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
		<Button class="shrink-0" variant="ghost" label="Templates" @click="emit('templates')" />
	</div>
</template>

<script setup>
// The agents of the Agents page as one horizontal strip under the page header: each agent is
// its face (the name in a Tooltip), the selected one a pill with its name, tinted in its own
// colour, and New agent and Templates at the end. A turned-off agent sleeps. The app sidebar stays the only
// side navigation.
import { Badge, Button, Tooltip } from "frappe-ui";
import AgentAvatar from "./AgentAvatar.vue";

const HEX = /^#[0-9a-fA-F]{6}$/;
const off = (a) => a.enabled === 0 || a.enabled === false;

// The selected pill: a soft tint and a thin ring in the agent's colour (neutral without one).
function pickedStyle(a) {
	const c = a.avatar && HEX.test(a.avatar.color || "") ? a.avatar.color : "#4b5563";
	return {
		backgroundColor: `color-mix(in srgb, ${c} 14%, transparent)`,
		boxShadow: `inset 0 0 0 1px color-mix(in srgb, ${c} 35%, transparent)`,
	};
}

// A reply not looked at yet: a dark dot with a ring, readable on every agent colour.
const DOT = {
	role: "img",
	"aria-label": "New reply",
	class: "absolute -right-0.5 -top-0.5 size-2 rounded-full bg-ink-gray-9 ring-2 ring-surface-white",
};

defineProps({
	agents: { type: Array, default: () => [] },
	selected: { type: String, default: "" },
	// row names of the agents with a reply the person has not looked at
	unread: { type: Array, default: () => [] },
	disabled: { type: Boolean, default: false },
	disabledReason: { type: String, default: "" },
});
const emit = defineEmits(["select", "create", "templates"]);
</script>
