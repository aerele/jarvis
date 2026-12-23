<template>
	<div class="flex min-w-0 flex-1 flex-col overflow-hidden">
		<!-- The agent: a large avatar and its name centred, the gear at the
		     top right, Share under the name for the owner. -->
		<div
			v-show="!runsOpen"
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
			</div>
			<AgentAvatar :avatar="agent.avatar" size="xl" animated />
			<span
				class="max-w-full min-w-0 truncate text-lg font-medium text-ink-gray-9"
				data-agent-name
				>{{ agent.agent_name }}</span
			>
			<!-- Under the name: a live agent's owner sees Live and Share; a draft has neither (it is
			     only theirs until it goes live); everyone else sees "Shared with you". -->
			<div v-if="agent.is_owner && !agent.draft" class="flex items-center gap-2">
				<Badge data-live-badge variant="subtle" theme="green" label="Live" />
				<Button label="Share" iconLeft="users" @click="accessOpen = true" />
			</div>
			<Badge
				v-else-if="!agent.is_owner"
				variant="subtle"
				theme="gray"
				label="Shared with you"
			/>
		</div>

		<AgentDraftSection
			v-show="!runsOpen"
			:agent="agent"
			class="shrink-0 pb-3"
			@updated="onDraftUpdated"
		/>

		<!-- One scrollable column: Needs you, the Activity | Library switch, then the view. Both
		     views stay mounted (v-show), so switching refetches nothing. -->
		<AgentRunsView v-if="runsOpen" :agent="agent" @back="runsOpen = false" />
		<div v-show="!runsOpen" data-activity class="min-h-0 flex-1 overflow-y-auto">
			<h2 class="sr-only">Activity</h2>
			<div class="flex flex-col gap-6 px-5 pb-6 pt-3">
				<!-- A shared person has runs too (their own copies of routines): the run view with
				     its Approve and Reject must stay reachable for them. -->
				<AgentRunsSection :key="'runs-' + agent.name" :agent="agent" :tick="tick">
					<template #default="{ hasRuns, lastRun }">
						<TabButtons
							data-panel-tabs
							class="w-full [&>div]:flex [&>div]:w-full"
							:buttons="tabButtons"
							v-model="tab"
						/>
						<div
							v-show="tab === 'activity'"
							data-view="activity"
							class="flex flex-col gap-6"
						>
							<AgentRoutinesSection
								:key="'routines-' + agent.name"
								:agent="agent"
								:thread="thread"
								:tick="tick"
								:has-runs="hasRuns"
								:last-run="lastRun"
								@ask="(text) => emit('ask', text)"
								@send="(text) => emit('send', text)"
								@view-runs="runsOpen = true"
								@change-rules="askChangeRules"
								@open-settings="openSettings"
								@practiced="reloadAgent"
							/>
							<AgentComputerSection :agent="agent" @setup="openComputerSettings" />
							<section data-section="connections" class="flex flex-col gap-2">
								<h3 class="px-1 text-sm text-ink-gray-7">Connections</h3>
								<div
									class="divide-y divide-outline-gray-1 rounded-xl bg-surface-gray-1"
								>
									<AgentAppsSection
										:key="'apps-' + agent.name"
										:agent="agent"
										:refresh="tick"
										@choose="openAbilitiesSettings"
									/>
									<AgentTelegramSection
										v-if="agent.is_owner"
										:key="'telegram-' + agent.name"
										:agent="agent"
										@updated="(a) => emit('updated', a)"
									/>
								</div>
							</section>
						</div>
						<div v-show="tab === 'library'" data-view="library">
							<AgentLibrarySection
								:key="'library-' + agent.name"
								:agent="agent"
								:active="tab === 'library'"
								@count="(n) => (libraryCount = n)"
							/>
						</div>
						<div
							v-if="agent.is_owner"
							v-show="tab === 'settings'"
							data-view="settings"
						>
							<AgentSettingsTab
								:key="'settings-' + agent.name"
								:agent="agent"
								@count="(n) => (settingsCount = n)"
							/>
						</div>
						<div v-if="tab === 'changes'" data-view="changes">
							<AgentChangesList :key="'changes-' + agent.name" :agent="agent.name" />
						</div>
					</template>
				</AgentRunsSection>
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
			@change-rules="askChangeRules"
		/>
		<AgentSetupDialog
			v-if="rulesOpen"
			v-model="rulesOpen"
			:edit-agent="{ name: agent.name, agent_name: agent.agent_name || agent.name }"
			@edited="rulesSaved"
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
// The selected agent as a column beside its chat: a head (large avatar, name, Share for the owner
// or "Shared with you" for a shared person, the gear for its settings, a hide control), then one
// scrollable column: Needs you (only when a run waits), an Activity | Library switch, and the
// view. Activity = Routines (2 rows, View all, View runs), Computer and Connections (Apps and,
// for the owner, Telegram); Library = what the agent made or kept. Both views stay mounted. The settings Dialog holds the rest (name, look, brief,
// what it may do, model, memory, Enabled, Start over, Delete). The chat itself is the page.
import { computed, ref, watch } from "vue";
import { Badge, Button, TabButtons, Tooltip, toast } from "frappe-ui";
import { deleteAgent, getAgent } from "@/api/agentsFramework";
import { resetUserAgentChat } from "@/api/userAgents";
import { errHtml } from "@/lib/errors";
import { useAgentRefresh } from "@/lib/agentRefresh";
import AgentAvatar from "./AgentAvatar.vue";
import AgentAppsSection from "./AgentAppsSection.vue";
import AgentLibrarySection from "./AgentLibrarySection.vue";
import AgentChangesList from "./AgentChangesList.vue";
import AgentComputerSection from "./AgentComputerSection.vue";
import AgentRoutinesSection from "./AgentRoutinesSection.vue";
import AgentRunsSection from "./AgentRunsSection.vue";
import AgentRunsView from "./AgentRunsView.vue";
import AgentTelegramSection from "./AgentTelegramSection.vue";
import AgentSettingsDialog from "./AgentSettingsDialog.vue";
import AgentSettingsTab from "./AgentSettingsTab.vue";
import AgentSetupDialog from "./AgentSetupDialog.vue";
import AgentAccessDialog from "./AgentAccessDialog.vue";
import AgentConfirmDialog from "./AgentConfirmDialog.vue";
import AgentDraftSection from "./AgentDraftSection.vue";

// `thread` is false where no chat is open (the /agents fallback), so there is nothing to start over.
const props = defineProps({
	agent: { type: Object, required: true },
	thread: { type: Boolean, default: true },
	// the side column of a thread: it offers a control to hide itself
	// the frame bumps this when a card in the chat was settled: the routines and runs read again
	refreshKey: { type: Number, default: 0 },
});
const emit = defineEmits(["updated", "deleted", "restarted", "ask", "send"]);

// The Activity column reads its routines and runs again on a signal from the frame, when the
// page regains focus and every 30 s while the panel is open (a routine saved from the chat shows).
const tick = ref(0);
const bump = () => tick.value++;
watch(() => props.refreshKey, bump);
useAgentRefresh(bump, { intervalMs: 30000 });

// Activity (routines, computer, connections) or Library; the Library label carries its count.
const tab = ref("activity");
// The owner's Settings tab (typed settings the routines read) shows only when the agent has some.
const settingsCount = ref(0);
// the Runs view swaps the whole body (head, draft card and Activity) until Back
const runsOpen = ref(false);
watch(
	() => props.agent.name,
	() => {
		runsOpen.value = false;
		settingsCount.value = 0;
		if (tab.value === "settings") tab.value = "activity";
	}
);
const libraryCount = ref(0);
const tabButtons = computed(() => [
	{ label: "Activity", value: "activity", class: "flex-1" },
	{
		label: libraryCount.value > 0 ? `Library ${libraryCount.value}` : "Library",
		value: "library",
		class: "flex-1",
	},
	...(props.agent.is_owner && settingsCount.value > 0
		? [{ label: "Settings", value: "settings", class: "flex-1" }]
		: []),
	{ label: "Changes", value: "changes", class: "flex-1" },
]);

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
// "Choose apps" opens the Abilities tab, where the agent's apps are ticked.
function openAbilitiesSettings() {
	settingsSection.value = "abilities";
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
const rulesOpen = ref(false);
function askChangeRules() {
	settingsOpen.value = false;
	rulesOpen.value = true;
}
function rulesSaved() {
	toast.success("Rules saved");
	reloadAgent();
}
function askDelete() {
	settingsOpen.value = false;
	deleteOpen.value = true;
}

// Go live (or any draft change): the new agent row goes up, and the routines are read again at once,
// so a stale "needs practice" never shows until the next reload.
function onDraftUpdated(a) {
	emit("updated", a);
	bump();
}

// A routine was put in the practice, or the practice passed: the agent row says what is left.
async function reloadAgent() {
	try {
		emit("updated", await getAgent(props.agent.name));
	} catch {
		// the next roster read catches up
	}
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
