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
			<Button
				variant="solid"
				label="Chat"
				iconLeft="message-circle"
				:loading="chatting"
				:disabled="!agent.enabled"
				@click="chat"
			/>
		</div>

		<TabBar
			class="shrink-0"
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
				@deleted="(n) => emit('deleted', n)"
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

		<AgentAccessDialog
			v-if="agent.is_owner"
			v-model="accessOpen"
			:agent="agent"
			@saved="(a) => emit('updated', { ...agent, ...a })"
		/>
	</div>
</template>

<script setup>
// The selected agent: header (avatar, name, Share, Chat) and the five tabs.
import { computed, ref, watch } from "vue";
import { useRouter } from "vue-router";
import { Badge, Button, toast } from "frappe-ui";
import TabBar from "@/components/list/TabBar.vue";
import { startUserAgentChat } from "@/api/userAgents";
import { errHtml } from "@/lib/errors";
import AgentAvatar from "./AgentAvatar.vue";
import AgentBriefTab from "./AgentBriefTab.vue";
import AgentRoutinesTab from "./AgentRoutinesTab.vue";
import AgentIntegrationsTab from "./AgentIntegrationsTab.vue";
import AgentMemoryTab from "./AgentMemoryTab.vue";
import AgentRunsTab from "./AgentRunsTab.vue";
import AgentAccessDialog from "./AgentAccessDialog.vue";

const props = defineProps({ agent: { type: Object, required: true } });
const emit = defineEmits(["updated", "deleted"]);
const router = useRouter();

const tab = ref("brief");
const accessOpen = ref(false);
const chatting = ref(false);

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

async function chat() {
	chatting.value = true;
	try {
		const res = (await startUserAgentChat(props.agent.name)) || {};
		if (res.conversation) router.push("/c/" + res.conversation);
	} catch (e) {
		toast.error(errHtml(e));
	} finally {
		chatting.value = false;
	}
}
</script>
