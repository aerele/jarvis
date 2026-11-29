<template>
	<div class="flex min-w-0 flex-1 flex-col overflow-hidden">
		<div class="flex shrink-0 items-center gap-3 border-b px-5 py-3">
			<AgentAvatar :avatar="agent.avatar" size="lg" />
			<div class="flex min-w-0 flex-1 items-center gap-2">
				<span class="truncate text-lg font-medium text-ink-gray-9">{{
					agent.agent_name
				}}</span>
				<Badge
					v-if="!agent.is_owner"
					variant="subtle"
					theme="gray"
					label="Shared with you"
				/>
			</div>
			<Button
				v-if="agent.is_owner"
				label="Share"
				iconLeft="users"
				@click="accessOpen = true"
			/>
			<Dropdown :options="menuOptions" align="end">
				<Button icon="more-horizontal" variant="ghost" label="Agent actions" />
			</Dropdown>
		</div>

		<!-- Five tabs in the 380px column: a tighter gap and side padding, and a scroll as the fallback. -->
		<TabBar
			class="shrink-0 overflow-x-auto !gap-3.5 !px-4"
			:tabs="tabs"
			:model-value="tab"
			@update:model-value="(v) => (tab = v)"
		/>

		<div class="min-h-0 flex-1 overflow-y-auto">
			<AgentBriefTab
				v-if="tab === 'brief'"
				:key="agent.name"
				:agent="agent"
				@updated="(a) => emit('updated', a)"
			/>
			<AgentRoutinesTab v-else-if="tab === 'routines'" :key="agent.name" :agent="agent" />
			<AgentIntegrationsTab
				v-else-if="tab === 'integrations'"
				:key="agent.name"
				:agent="agent"
				@updated="(a) => emit('updated', a)"
			/>
			<AgentMemoryTab v-else-if="tab === 'memories'" :key="agent.name" :agent="agent" />
			<AgentRunsTab v-else-if="tab === 'runs'" :key="agent.name" :agent="agent" />
		</div>

		<AgentConfirmDialog
			v-model="restartOpen"
			:title="`Start over with ${agent.agent_name}?`"
			:message="`This starts a fresh chat with ${agent.agent_name}. The old chat is archived.`"
			confirm-label="Start over"
			:loading="restarting"
			@confirm="restart"
		/>
		<AgentConfirmDialog
			v-model="deleteOpen"
			:title="`Delete ${agent.agent_name}?`"
			message="Deletes the agent, its routines and their run history. This can't be undone."
			:loading="deleting"
			@confirm="confirmDelete"
		/>
		<AgentAccessDialog
			v-if="agent.is_owner"
			v-model="accessOpen"
			:agent="agent"
			@saved="(a) => emit('updated', { ...agent, ...a })"
		/>
	</div>
</template>

<script setup>
// The selected agent as a column beside its chat: header (avatar, name, Share, a menu with
// Start over and Delete agent) and the five tabs. The chat itself is the page.
import { computed, ref, watch } from "vue";
import { Badge, Button, Dropdown, toast } from "frappe-ui";
import TabBar from "@/components/list/TabBar.vue";
import { deleteAgent } from "@/api/agentsFramework";
import { resetUserAgentChat } from "@/api/userAgents";
import { errHtml } from "@/lib/errors";
import AgentAvatar from "./AgentAvatar.vue";
import AgentBriefTab from "./AgentBriefTab.vue";
import AgentRoutinesTab from "./AgentRoutinesTab.vue";
import AgentIntegrationsTab from "./AgentIntegrationsTab.vue";
import AgentMemoryTab from "./AgentMemoryTab.vue";
import AgentRunsTab from "./AgentRunsTab.vue";
import AgentAccessDialog from "./AgentAccessDialog.vue";
import AgentConfirmDialog from "./AgentConfirmDialog.vue";

// `thread` is false where no chat is open (the /agents fallback), so there is nothing to start over.
const props = defineProps({
	agent: { type: Object, required: true },
	thread: { type: Boolean, default: true },
});
const emit = defineEmits(["updated", "deleted", "restarted"]);

const tab = ref("brief");
const accessOpen = ref(false);
const restartOpen = ref(false);
const restarting = ref(false);
const deleteOpen = ref(false);
const deleting = ref(false);

const tabs = computed(() => [
	{ label: "Brief", value: "brief" },
	{ label: "Routines", value: "routines" },
	{ label: "Integrations", value: "integrations" },
	{ label: "Memories", value: "memories" },
	...(props.agent.is_owner ? [{ label: "Runs", value: "runs" }] : []),
]);
watch(tabs, (t) => {
	if (!t.some((x) => x.value === tab.value)) tab.value = "brief";
});

const menuOptions = computed(() => [
	...(props.thread
		? [{ label: "Start over", icon: "rotate-ccw", onClick: () => (restartOpen.value = true) }]
		: []),
	...(props.agent.is_owner
		? [
				{
					label: "Delete agent",
					icon: "trash-2",
					theme: "red",
					onClick: () => (deleteOpen.value = true),
				},
		  ]
		: []),
]);

// A fresh thread; the old one is archived by the server. The frame routes to the new one.
async function restart() {
	restarting.value = true;
	try {
		const res = await resetUserAgentChat(props.agent.name);
		restartOpen.value = false;
		emit("restarted", res);
	} catch (e) {
		toast.error(errHtml(e));
	} finally {
		restarting.value = false;
	}
}

async function confirmDelete() {
	deleting.value = true;
	try {
		await deleteAgent(props.agent.name);
		deleteOpen.value = false;
		emit("deleted", props.agent.name);
	} catch (e) {
		toast.error(errHtml(e));
	} finally {
		deleting.value = false;
	}
}
</script>
