<template>
	<div class="flex min-w-0 flex-1 flex-col overflow-hidden">
		<!-- The agent: a large avatar and its name centred, the gear and the collapse control at the
		     top right, Share under the name for the owner. -->
		<div
			data-panel-head
			class="relative flex shrink-0 flex-col items-center gap-2 px-5 pb-3 pt-6"
		>
			<div class="absolute right-3 top-3 flex items-center gap-1">
				<Tooltip text="Agent settings">
					<Button
						variant="ghost"
						icon="settings"
						label="Agent settings"
						@click="openSettings"
					/>
				</Tooltip>
				<Tooltip v-if="collapsible" text="Hide panel">
					<Button
						variant="ghost"
						icon="chevrons-right"
						label="Hide panel"
						@click="emit('collapse')"
					/>
				</Tooltip>
			</div>
			<AgentAvatar :avatar="agent.avatar" size="xl" />
			<div class="flex max-w-full min-w-0 items-center justify-center gap-2">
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
		</div>

		<!-- One column, no tabs: what is waiting, the routines, the latest runs, the apps. -->
		<div data-activity class="min-h-0 flex-1 overflow-y-auto">
			<h2 class="sr-only">Activity</h2>
			<div class="flex flex-col gap-6 px-5 pb-6 pt-3">
				<!-- A shared person has runs too (their own copies of routines): the run view with
				     its Approve and Reject must stay reachable for them. -->
				<AgentRunsSection :key="'runs-' + agent.name" :agent="agent" :tick="tick">
					<template #routines>
						<AgentRoutinesSection
							:key="'routines-' + agent.name"
							:agent="agent"
							:thread="thread"
							:tick="tick"
							@ask="(text) => emit('ask', text)"
						/>
						<AgentComputerSection :agent="agent" @setup="openComputerSettings" />
					</template>
				</AgentRunsSection>
				<AgentAppsSection :key="'apps-' + agent.name" :agent="agent" />
				<AgentTelegramSection
					v-if="agent.is_owner"
					:key="'telegram-' + agent.name"
					:agent="agent"
					@updated="(a) => emit('updated', a)"
				/>
			</div>
		</div>

		<AgentSettingsDialog
			v-model="settingsOpen"
			:section="settingsSection"
			:agent="agent"
			:thread="thread"
			@updated="(a) => emit('updated', a)"
			@restart="askRestart"
			@delete="askDelete"
		/>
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
// The selected agent as a column beside its chat: a head (large avatar, name, Share, the gear for
// its settings, a hide control) and one scrollable Activity column: Waiting for you, Routines, Recent runs,
// Apps and, for the owner, Telegram. The settings Dialog holds the rest (name, look, brief,
// what it may do, model, memory, Enabled, Start over, Delete). The chat itself is the page.
import { ref, watch } from "vue";
import { Badge, Button, Tooltip, toast } from "frappe-ui";
import { deleteAgent } from "@/api/agentsFramework";
import { resetUserAgentChat } from "@/api/userAgents";
import { errHtml } from "@/lib/errors";
import { useAgentRefresh } from "@/lib/agentRefresh";
import AgentAvatar from "./AgentAvatar.vue";
import AgentAppsSection from "./AgentAppsSection.vue";
import AgentComputerSection from "./AgentComputerSection.vue";
import AgentRoutinesSection from "./AgentRoutinesSection.vue";
import AgentRunsSection from "./AgentRunsSection.vue";
import AgentTelegramSection from "./AgentTelegramSection.vue";
import AgentSettingsDialog from "./AgentSettingsDialog.vue";
import AgentAccessDialog from "./AgentAccessDialog.vue";
import AgentConfirmDialog from "./AgentConfirmDialog.vue";

// `thread` is false where no chat is open (the /agents fallback), so there is nothing to start over.
const props = defineProps({
	agent: { type: Object, required: true },
	thread: { type: Boolean, default: true },
	// the side column of a thread: it offers a control to hide itself
	collapsible: { type: Boolean, default: false },
	// the frame bumps this when a card in the chat was settled: the routines and runs read again
	refreshKey: { type: Number, default: 0 },
});
const emit = defineEmits(["updated", "deleted", "restarted", "ask", "collapse"]);

// The Activity column reads its routines and runs again on a signal from the frame, when the
// page regains focus and every 30 s while the panel is open (a routine saved from the chat shows).
const tick = ref(0);
const bump = () => tick.value++;
watch(() => props.refreshKey, bump);
useAgentRefresh(bump, { intervalMs: 30000 });

const settingsOpen = ref(false);
// the part of the settings to scroll to when they open from a card ("computer")
const settingsSection = ref("");
function openSettings() {
	settingsSection.value = "";
	settingsOpen.value = true;
}
function openComputerSettings() {
	settingsSection.value = "computer";
	settingsOpen.value = true;
}
const accessOpen = ref(false);
const restartOpen = ref(false);
const restarting = ref(false);
const deleteOpen = ref(false);
const deleting = ref(false);

// The settings close first: two Dialogs on top of each other fight over focus.
function askRestart() {
	settingsOpen.value = false;
	restartOpen.value = true;
}
function askDelete() {
	settingsOpen.value = false;
	deleteOpen.value = true;
}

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
