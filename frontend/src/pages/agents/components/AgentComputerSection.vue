<template>
	<section class="flex flex-col gap-2" data-section="computer">
		<h3 class="px-1 text-sm text-ink-gray-5">Computer</h3>

		<!-- Not offered on this site: the one placeholder, no switch, no button. -->
		<template v-if="!agent.computer_available">
			<div class="flex items-center gap-3 rounded-xl bg-surface-gray-1 px-4 py-3">
				<FeatherIcon name="monitor" class="size-4 shrink-0 text-ink-gray-5" />
				<div class="min-w-0 flex-1">
					<div class="truncate text-base text-ink-gray-9">
						{{ agent.agent_name }}'s computer
					</div>
					<div class="truncate text-p-sm text-ink-gray-5">Not set up yet</div>
				</div>
				<Badge variant="subtle" theme="gray" label="Coming soon" />
			</div>
			<p class="px-1 text-p-sm text-ink-gray-5">A browser this agent can use for you.</p>
		</template>

		<div v-else-if="!info" class="px-1 text-sm text-ink-gray-5">
			<template v-if="!error">Loading…</template>
		</div>

		<div v-else class="flex flex-col gap-3 rounded-xl bg-surface-gray-1 px-4 py-3">
			<div v-if="info.state === 'off'" class="flex items-center gap-3" data-state="off">
				<FeatherIcon name="monitor" class="size-4 shrink-0 text-ink-gray-5" />
				<p class="min-w-0 flex-1 text-p-base text-ink-gray-7">
					This agent has no computer.
				</p>
				<Button v-if="agent.is_owner" label="Set up" @click="emit('setup')" />
			</div>

			<div
				v-else-if="info.state === 'closed'"
				class="flex items-center gap-3"
				data-state="closed"
			>
				<FeatherIcon name="monitor" class="size-4 shrink-0 text-ink-gray-5" />
				<p class="min-w-0 flex-1 text-p-base text-ink-gray-7">
					The computer is closed. The agent opens it when it needs it.
				</p>
			</div>

			<template v-else>
				<div class="flex items-center gap-3" :data-state="'ready-' + info.control">
					<FeatherIcon name="monitor" class="size-4 shrink-0 text-ink-gray-5" />
					<div class="min-w-0 flex-1 truncate text-base text-ink-gray-9" data-page>
						{{ pageLine }}
					</div>
					<Badge
						v-if="inControl"
						variant="subtle"
						theme="blue"
						label="You are in control"
					/>
					<Badge v-else variant="subtle" theme="green" label="Agent is working" />
				</div>
				<div class="flex flex-wrap gap-2">
					<template v-if="inControl">
						<Button
							label="Open the screen"
							:loading="busy === 'open'"
							:disabled="!!busy"
							@click="openScreen"
						/>
						<Button
							variant="solid"
							label="Hand back"
							:loading="busy === 'back'"
							:disabled="!!busy"
							@click="handBackNow"
						/>
					</template>
					<Button
						v-else
						variant="solid"
						label="Take control"
						:loading="busy === 'take'"
						:disabled="!!busy"
						@click="take"
					/>
					<Button label="Close" :disabled="!!busy" @click="closeOpen = true" />
				</div>
				<p v-if="blocked" data-blocked class="text-p-sm text-ink-gray-6">
					Your browser did not open the screen. Press Open the screen.
				</p>
				<p v-if="inControl" class="text-p-sm text-ink-gray-5">
					The agent waits while you are in control.
				</p>
			</template>

			<ErrorMessage :message="error" />
		</div>
		<ErrorMessage v-if="!info" :message="error" />

		<AgentConfirmDialog
			v-model="closeOpen"
			title="Close the computer?"
			message="Everything on it is cleared. Files you did not save are lost."
			confirm-label="Close"
			:loading="busy === 'close'"
			@confirm="closeNow"
		/>
	</section>
</template>

<script setup>
// The Computer section of the Activity column. Where the site offers a computer it shows the
// person's own computer with this agent: closed, or open with the agent working or the person
// in control. The person sees the screen only while they hold control (it opens in a new tab
// through a one-time link); the agent waits meanwhile. While open the card reads again every
// 5 seconds, but only while this tab is visible. Where the site has no computer it stays the
// one "Coming soon" placeholder.
import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { Badge, Button, ErrorMessage, FeatherIcon } from "frappe-ui";
import * as api from "@/api/agentsFramework";
import { errMessage } from "@/lib/errors";
import AgentConfirmDialog from "./AgentConfirmDialog.vue";

const POLL_MS = 5000;

const props = defineProps({ agent: { type: Object, required: true } });
const emit = defineEmits(["setup"]);

const info = ref(null);
const error = ref("");
const busy = ref("");
const closeOpen = ref(false);
const blocked = ref(false);
// the one-time link of a screen the browser would not open
let pendingUrl = "";
let timer = null;

const inControl = computed(() => info.value?.control === "person");
const pageLine = computed(() => (info.value && (info.value.title || info.value.url)) || "Open");

async function load() {
	if (!props.agent.computer_available) return;
	try {
		info.value = await api.getComputer(props.agent.name);
		error.value = "";
	} catch (e) {
		error.value = errMessage(e);
	}
}

function stopPolling() {
	if (timer) clearInterval(timer);
	timer = null;
}
function syncPolling() {
	const want = info.value?.state === "ready" && !document.hidden;
	if (want && !timer) timer = setInterval(() => load(), POLL_MS);
	else if (!want) stopPolling();
}
function onVisibility() {
	if (!document.hidden && info.value?.state === "ready") load();
	syncPolling();
}

// One action: the busy flag, the backend's own sentence as an inline error, then a fresh read.
async function act(key, fn) {
	busy.value = key;
	error.value = "";
	let failed = "";
	try {
		await fn();
	} catch (e) {
		failed = errMessage(e);
	} finally {
		busy.value = "";
	}
	await load();
	if (failed) error.value = failed;
}

function show(url) {
	const w = window.open(url, "_blank");
	if (w) w.opener = null;
	blocked.value = !w;
	pendingUrl = w ? "" : url;
}

function take() {
	return act("take", async () => {
		const res = await api.takeControl(props.agent.name);
		show(res.view_url);
	});
}
function openScreen() {
	if (pendingUrl) {
		show(pendingUrl);
		return;
	}
	return act("open", async () => {
		const res = await api.takeControl(props.agent.name);
		show(res.view_url);
	});
}
function handBackNow() {
	return act("back", async () => {
		await api.handBack(props.agent.name);
		blocked.value = false;
		pendingUrl = "";
	});
}
async function closeNow() {
	await act("close", async () => {
		await api.closeComputer(props.agent.name);
		blocked.value = false;
		pendingUrl = "";
	});
	closeOpen.value = false;
}

watch(() => info.value?.state, syncPolling);
watch(
	() => `${props.agent.name}|${props.agent.computer_available}|${props.agent.computer}`,
	() => {
		info.value = null;
		blocked.value = false;
		pendingUrl = "";
		load();
	},
);
onMounted(() => {
	document.addEventListener("visibilitychange", onVisibility);
	load();
});
onBeforeUnmount(() => {
	document.removeEventListener("visibilitychange", onVisibility);
	stopPolling();
});
</script>
