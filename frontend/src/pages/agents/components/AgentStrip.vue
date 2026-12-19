<template>
	<div data-agent-strip class="flex min-w-0 items-center gap-1">
		<!-- Faces only: the name of the open agent is already in the chat header beside them. The
		     open one has a ring in its own colour; the row scrolls, "+" stays in view. -->
		<div data-agent-scroll class="flex min-w-0 items-center gap-1.5 overflow-x-auto p-0.5">
			<Tooltip
				v-for="a in shown"
				:key="a.name"
				:text="
					off(a)
						? `${a.agent_name} (off)`
						: a.draft && a.is_owner
						? `${a.agent_name} (draft)`
						: a.agent_name
				"
			>
				<Button
					class="relative shrink-0 !rounded-full !p-0 [&>span]:!overflow-visible"
					:class="[
						a.name === selected ? '!size-9' : '!size-7',
						off(a) && a.name !== selected ? 'opacity-60' : '',
					]"
					variant="ghost"
					:aria-pressed="String(a.name === selected)"
					:aria-label="a.agent_name"
					:data-agent="a.name"
					@click="emit('select', a.name)"
				>
					<span class="relative inline-flex">
						<span
							class="inline-flex"
							:style="a.name === selected ? pickedStyle(a) : null"
						>
							<AgentAvatar
								:avatar="a.avatar"
								:size="a.name === selected ? 'chat' : 'strip'"
								:sleeping="off(a)"
							/>
						</span>
						<span v-if="a.draft && a.is_owner" data-draft-badge v-bind="DRAFT" />
						<span v-if="unread.includes(a.name)" data-unread v-bind="DOT" />
					</span>
				</Button>
			</Tooltip>
		</div>
		<!-- Phone: the open face and two more; the rest are one tap away under "+N". -->
		<Dropdown v-if="rest.length" :options="restOptions" placement="bottom">
			<Button data-agent-more class="shrink-0" variant="ghost" :label="`+${rest.length}`" />
		</Dropdown>
		<Tooltip :text="disabled && disabledReason ? disabledReason : 'New agent'">
			<Button
				data-new-agent
				class="shrink-0 !rounded-full"
				variant="ghost"
				icon="plus"
				label="New agent"
				:disabled="disabled"
				@click="emit('create')"
			/>
		</Tooltip>
	</div>
</template>

<script setup>
// The agents as small faces in the chat header (the name in a Tooltip), to switch between
// them; the open one has a ring in its own colour, "+" makes a new one. A turned-off agent
// sleeps; an owner's draft has a small orange dot. The app sidebar
// only links to the Agents page: it never lists the agents.
import { computed } from "vue";
import { Button, Dropdown, Tooltip } from "frappe-ui";
import { useShellStore } from "@/stores/shell";
import AgentAvatar from "./AgentAvatar.vue";

const HEX = /^#[0-9a-fA-F]{6}$/;
const off = (a) => a.enabled === 0 || a.enabled === false;

// The open agent: a ring that follows the face's own outline (a circle would cut into the
// bubble): a 2px gap in the page colour, then 2px in the agent's line colour (--agent-line, set
// by the frame; the face colour, or neutral, without one). The face is 28px, the others 22px.
const outline = (c, w) =>
	[
		[w, 0],
		[-w, 0],
		[0, w],
		[0, -w],
	]
		.map(([x, y]) => `drop-shadow(${x}px ${y}px 0 ${c})`)
		.join(" ");
function pickedStyle(a) {
	const c = a.avatar && HEX.test(a.avatar.color || "") ? a.avatar.color : "#4b5563";
	return {
		filter: `${outline("var(--surface, #fff)", 2)} ${outline(`var(--agent-line, ${c})`, 2)}`,
	};
}

// An owner's draft agent: a small orange dot at the bottom right (the reply dot is at the top).
const DRAFT = {
	role: "img",
	"aria-label": "Draft",
	class: "absolute -bottom-0.5 -right-0.5 size-2 rounded-full bg-orange-500 ring-2 ring-surface-white",
};

// A reply not looked at yet: a dark dot with a ring, readable on every agent colour.
const DOT = {
	role: "img",
	"aria-label": "New reply",
	class: "absolute -right-0.5 -top-0.5 size-2 rounded-full bg-surface-gray-7 ring-2 ring-surface-white",
};

const props = defineProps({
	agents: { type: Array, default: () => [] },
	selected: { type: String, default: "" },
	// row names of the agents with a reply the person has not looked at
	unread: { type: Array, default: () => [] },
	disabled: { type: Boolean, default: false },
	disabledReason: { type: String, default: "" },
});
const emit = defineEmits(["select", "create"]);

const shell = useShellStore();
const PHONE_FACES = 3;
// On a phone only PHONE_FACES show: the open agent first, then the next ones in order.
const ordered = computed(() => {
	const open = props.agents.find((a) => a.name === props.selected);
	return open ? [open, ...props.agents.filter((a) => a !== open)] : props.agents;
});
const capped = computed(() => shell.mobile && props.agents.length > PHONE_FACES);
const shown = computed(() => (capped.value ? ordered.value.slice(0, PHONE_FACES) : props.agents));
const rest = computed(() => (capped.value ? ordered.value.slice(PHONE_FACES) : []));
const restOptions = computed(() =>
	rest.value.map((a) => ({ label: a.agent_name, onClick: () => emit("select", a.name) }))
);
</script>
