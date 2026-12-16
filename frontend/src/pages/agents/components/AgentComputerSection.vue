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
				<button
					v-if="info.can_watch !== false"
					type="button"
					data-preview
					aria-label="Open the computer"
					class="aspect-video w-full overflow-hidden rounded-lg border border-outline-gray-2 bg-surface-gray-2 focus:outline-none focus-visible:ring-2 focus-visible:ring-outline-gray-4"
					@click="viewerOpen = true"
				>
					<img v-if="picture" :src="picture" alt="" class="size-full object-cover" />
					<span
						v-else
						data-placeholder
						class="flex size-full items-center justify-center"
					>
						<FeatherIcon name="monitor" class="size-6 text-ink-gray-4" />
					</span>
				</button>
				<p v-if="masked" data-masked class="text-p-sm text-ink-gray-5">
					Hidden while a password is on the page.
				</p>
				<div class="flex items-center gap-2" :data-state="'ready-' + info.control">
					<Badge
						v-if="inControl"
						variant="subtle"
						theme="blue"
						label="You are in control"
					/>
					<Badge v-else variant="subtle" theme="green" label="Agent is working" />
					<div class="min-w-0 flex-1 truncate text-p-base text-ink-gray-7" data-page>
						{{ pageLine }}
					</div>
				</div>
				<div class="flex flex-wrap gap-2">
					<Button label="Close" :disabled="!!busy" @click="closeOpen = true" />
					<Button
						variant="ghost"
						label="Recent activity"
						@click="activityOpen = !activityOpen"
					/>
				</div>
				<ComputerActivityList v-if="activityOpen" :agent="agent.name" />
			</template>

			<button
				v-if="info.keeps_work && info.state !== 'off'"
				type="button"
				data-library-row
				class="flex items-center gap-3 text-left"
				@click="emit('open-library')"
			>
				<FeatherIcon name="folder" class="size-4 shrink-0 text-ink-gray-5" />
				<div class="min-w-0 flex-1">
					<div class="truncate text-p-base text-ink-gray-9">Saves its work to the Library</div>
					<div class="truncate text-p-sm text-ink-gray-5" data-library-count>
						{{ fileCount === 1 ? "1 file" : `${fileCount} files` }}
					</div>
				</div>
				<FeatherIcon name="chevron-right" class="size-4 shrink-0 text-ink-gray-5" />
			</button>

			<ErrorMessage :message="error" />
		</div>
		<ErrorMessage v-if="!info" :message="error" />

		<ComputerViewerDialog
			v-if="viewerOpen"
			v-model="viewerOpen"
			:agent="agent"
			:control="info?.control || 'agent'"
			@closing="stopPolling"
			@closed="load"
		/>
		<AgentConfirmDialog
			v-model="closeOpen"
			title="Close the computer?"
			:message="
				info?.keeps_work
					? 'The work folder is kept for next time. Everything else on it is cleared.'
					: 'Everything on it is cleared. Files you did not save are lost.'
			"
			confirm-label="Close"
			:loading="busy === 'close'"
			@confirm="closeNow"
		/>
	</section>
</template>

<script setup>
// The Computer section of the Activity column. Where the site offers a computer it shows the
// person's own computer with this agent: closed, or open with a live picture of the desktop
// (read every 3 seconds, only while this tab is visible), who is in control and the page. The
// picture opens the viewer window. Where the site has no computer it stays the one "Coming
// soon" placeholder. The card itself is read every 5 seconds while open.
import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { Badge, Button, ErrorMessage, FeatherIcon } from "frappe-ui";
import * as api from "@/api/agentsFramework";
import { setIfChanged } from "@/lib/sameData";
import { errMessage } from "@/lib/errors";
import AgentConfirmDialog from "./AgentConfirmDialog.vue";
import ComputerActivityList from "./ComputerActivityList.vue";
import ComputerViewerDialog from "./ComputerViewerDialog.vue";

const POLL_MS = 5000;
const PREVIEW_MS = 3000;

const props = defineProps({ agent: { type: Object, required: true } });
const emit = defineEmits(["setup", "open-library"]);

const info = ref(null);
const error = ref("");
const busy = ref("");
const closeOpen = ref(false);
const viewerOpen = ref(false);
const activityOpen = ref(false);
// how many files the Library holds for this agent (the Library row)
const fileCount = ref(0);
// the last picture of the desktop: kept while the next one loads or fails
const picture = ref("");
const masked = ref(false);
let timer = null;
let previewTimer = null;
let previewBusy = false;

const inControl = computed(() => info.value?.control === "person");
const pageLine = computed(() => (info.value && (info.value.title || info.value.url)) || "Open");

async function load() {
	if (!props.agent.computer_available) return;
	try {
		setIfChanged(info, await api.getComputer(props.agent.name));
		error.value = "";
	} catch (e) {
		error.value = errMessage(e);
	}
	if (info.value?.keeps_work && !countFor.value) loadCount();
}

// Same source as the Library tab; read once per agent, a failure leaves the count at 0.
const countFor = ref("");
async function loadCount() {
	countFor.value = props.agent.name;
	try {
		const data = await api.listSavedFiles(props.agent.name);
		fileCount.value = (data && (data.count || (data.files || []).length)) || 0;
	} catch {
		fileCount.value = 0;
	}
}

function stopPolling() {
	if (timer) clearInterval(timer);
	timer = null;
	if (previewTimer) clearInterval(previewTimer);
	previewTimer = null;
}
async function loadPreview() {
	if (previewBusy || info.value?.state !== "ready" || info.value.can_watch === false) return;
	previewBusy = true;
	try {
		const res = await api.getPreview(props.agent.name);
		if (res && res.closed) {
			// closed while the request was out: read the card, which stops the picture
			load();
		} else if (res && res.image) {
			if (picture.value !== res.image) picture.value = res.image;
			masked.value = !!res.masked;
		}
	} catch {
		// the last picture stays; the next read tries again
	} finally {
		previewBusy = false;
	}
}
// The agent opens the computer from the chat, so the card cannot know when it
// happens: while this agent has a computer, the card keeps reading its state
// (closed too, a cheap read) and shows the desktop as soon as it is open.
function hasComputer() {
	return !!info.value && info.value.state !== "off";
}
function syncPolling() {
	const visible = !document.hidden;
	const watchState = hasComputer() && visible;
	const ready = info.value?.state === "ready" && visible;
	if (watchState && !timer) timer = setInterval(() => load(), POLL_MS);
	if (!watchState && timer) {
		clearInterval(timer);
		timer = null;
	}
	if (ready && !previewTimer) {
		loadPreview();
		previewTimer = setInterval(loadPreview, PREVIEW_MS);
	}
	if (!ready && previewTimer) {
		clearInterval(previewTimer);
		previewTimer = null;
	}
	if (info.value?.state !== "ready") picture.value = "";
}
function onVisibility() {
	if (!document.hidden && hasComputer()) load();
	syncPolling();
}

async function closeNow() {
	busy.value = "close";
	error.value = "";
	let failed = "";
	stopPolling(); // no picture request may race the close
	try {
		await api.closeComputer(props.agent.name);
	} catch (e) {
		failed = errMessage(e);
	} finally {
		busy.value = "";
	}
	await load();
	syncPolling(); // a failed close leaves the computer open: the picture goes on
	if (failed) error.value = failed;
	closeOpen.value = false;
}

watch(() => info.value?.state, syncPolling);
watch(viewerOpen, (open) => open || syncPolling());
watch(
	() => `${props.agent.name}|${props.agent.computer_available}|${props.agent.computer}`,
	() => {
		info.value = null;
		countFor.value = "";
		fileCount.value = 0;
		picture.value = "";
		viewerOpen.value = false;
		load();
	}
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
