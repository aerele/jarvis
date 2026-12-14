<template>
	<Dialog
		:modelValue="modelValue"
		:options="{ title: `${agent.agent_name}'s computer`, size: '7xl' }"
		@update:modelValue="(v) => !v && requestClose()"
	>
		<template #body-content>
			<div class="flex flex-col gap-3">
				<div
					class="aspect-video max-h-[68vh] w-full overflow-hidden rounded-lg border border-outline-gray-2 bg-surface-gray-2"
				>
					<!-- The viewer page comes from the computer host, another origin. It needs scripts,
					     and its own origin for its live connection, so those two stay; everything
					     else is off. Safe only while the host origin differs from the site origin
					     (the backend refuses a host on the site's own origin). -->
					<iframe
						v-if="url"
						ref="frame"
						:key="url"
						:src="url"
						:title="`${agent.agent_name}'s computer`"
						sandbox="allow-scripts allow-same-origin"
						referrerpolicy="no-referrer"
						class="size-full border-0"
						@load="onLoad"
					/>
					<div
						v-else
						class="flex size-full items-center justify-center text-p-base text-ink-gray-5"
					>
						Opening the computer…
					</div>
				</div>

				<div class="flex flex-wrap items-center justify-between gap-2">
					<p data-mode-line class="text-p-base text-ink-gray-7">{{ line }}</p>
					<div class="flex flex-wrap gap-2">
						<Button
							variant="ghost"
							label="Recent activity"
							@click="activityOpen = !activityOpen"
						/>
						<Button
							v-if="mode === 'watch'"
							variant="solid"
							label="Take control"
							:loading="busy === 'take'"
							:disabled="!!busy || !url"
							@click="take"
						/>
						<Button
							v-else
							variant="solid"
							label="Hand back"
							:loading="busy === 'back'"
							:disabled="!!busy"
							@click="back"
						/>
					</div>
				</div>

				<p v-if="notice" data-notice class="text-p-base text-ink-gray-7">{{ notice }}</p>
				<div v-if="stopped" data-stopped class="flex flex-wrap items-center gap-2">
					<p class="text-p-base text-ink-gray-7">{{ STOPPED }}</p>
					<Button label="Retry" :disabled="!!busy" @click="retryNow" />
				</div>
				<ErrorMessage :message="error" />
				<ComputerActivityList v-if="activityOpen" :agent="agent.name" />

				<!-- Inline, inside this Dialog: a second Dialog on top would fight over focus. -->
				<div
					v-if="confirmClose"
					data-close-confirm
					class="flex flex-col gap-2 rounded-lg border p-3"
				>
					<p class="text-p-base font-medium text-ink-gray-9">Close the computer?</p>
					<p class="text-p-base text-ink-gray-7">
						Everything on it is cleared. Files you did not save are lost.
					</p>
					<div class="flex gap-2">
						<Button label="Cancel" @click="confirmClose = false" />
						<Button
							variant="solid"
							theme="red"
							label="Close"
							:loading="busy === 'close'"
							:disabled="!!busy"
							@click="closeComputerNow"
						/>
					</div>
				</div>
			</div>
		</template>
		<template #actions>
			<div class="flex justify-start">
				<Button
					label="Close the computer"
					:disabled="!!busy"
					@click="confirmClose = true"
				/>
			</div>
		</template>
	</Dialog>
</template>

<script setup>
// The window to watch an agent's computer inside Jarvis. It opens in WATCH mode: a view-only
// link, the agent keeps working. Take control swaps in the interactive link and the agent
// waits; Hand back swaps the view-only link in again. Closing the window only closes the
// window. If the person still holds control then, it is handed back first, so the agent is
// never left waiting on a window nobody sees. While open the card is read every 5 seconds:
// a closed computer closes the window too. When the viewer page says its video socket closed,
// a new link is asked for in the same mode (see reconnect). The page is another origin, so
// only its messages tell how it is: "open" when its socket is up, "closed" when it drops.
import { computed, onBeforeUnmount, ref, watch } from "vue";
import { Button, Dialog, ErrorMessage, toast } from "frappe-ui";
import * as api from "@/api/agentsFramework";
import { errMessage } from "@/lib/errors";
import ComputerActivityList from "./ComputerActivityList.vue";

const POLL_MS = 5000;
// a link request the backend refused because the link it was making expired
const EXPIRED = /expired|not valid|unknown_view_token|not found|forbidden|no longer/i;

const props = defineProps({
	modelValue: { type: Boolean, default: false },
	agent: { type: Object, required: true },
	// who holds control when the window opens ("agent" | "person")
	control: { type: String, default: "agent" },
});
const emit = defineEmits(["update:modelValue", "closed", "closing"]);

// waits before each new link after the video socket drops; five tries, then the person decides
const RETRY_WAITS_MS = [1000, 2000, 4000, 8000, 8000];
// a screen that stays connected this long after its "open" counts as a good connection
const STABLE_MS = 10000;
// a loaded page that never says "open" in this time (a used or stale link: the host answers
// an error page) is replaced with a new link
const OPEN_WAIT_MS = 8000;
const STOPPED = "The screen stopped. Open it again.";
const VIEW_MESSAGE = "jarvis-computer-view";

const HAND_BACK_FAILED = "Could not hand back. Click Hand back on the Computer card.";
const CONTROL_RETURNED = "Control went back to the agent.";

const mode = ref("watch");
const url = ref("");
const busy = ref("");
const error = ref("");
const notice = ref("");
const activityOpen = ref(false);
const confirmClose = ref(false);
const frame = ref(null);
const stopped = ref(false);
let tries = 0;
let retryTimer = null;
let stableTimer = null;
let openTimer = null;
let swapping = false; // a new-link request is out
let listening = false;
let timer = null;
let alive = 0; // a newer open, or a closed window, ends the running one
let handingBack = null; // the one hand back in flight: every caller shares it
let closing = null; // the one close of the window in flight

const line = computed(() =>
	mode.value === "control"
		? "You are in control. The agent waits."
		: "You are watching. The agent is working."
);

// One link request; an expired link is asked for once more.
async function link(kind) {
	const ask = kind === "control" ? api.takeControl : api.watchComputer;
	try {
		return (await ask(props.agent.name)).view_url;
	} catch (e) {
		if (!EXPIRED.test(errMessage(e)) || kind === "control") throw e;
		return (await ask(props.agent.name)).view_url;
	}
}

async function open() {
	const mine = ++alive;
	mode.value = "watch";
	url.value = "";
	error.value = "";
	notice.value = "";
	activityOpen.value = false;
	confirmClose.value = false;
	resetReconnect();
	listen();
	try {
		const person = props.control === "person";
		const next = await link(person ? "control" : "watch");
		if (mine !== alive) return;
		mode.value = person ? "control" : "watch";
		url.value = next;
	} catch (e) {
		if (mine === alive) error.value = errMessage(e);
	}
	if (mine === alive) startPolling();
}

// One hand back at a time: a second caller (the X and the unmount, or a double click) gets the
// call already in flight, never a second request.
function handBackOnce() {
	if (!handingBack) {
		handingBack = api.handBack(props.agent.name).finally(() => {
			handingBack = null;
		});
	}
	return handingBack;
}

async function take() {
	busy.value = "take";
	error.value = "";
	notice.value = "";
	const mine = alive;
	try {
		const next = await link("control");
		if (mine !== alive) {
			// the window closed while the request was out: control must not stay with nobody
			handBackOnce().catch(() => toast.error(HAND_BACK_FAILED));
			return;
		}
		mode.value = "control";
		resetReconnect();
		url.value = next;
	} catch (e) {
		if (mine === alive) error.value = errMessage(e);
	} finally {
		busy.value = "";
	}
}

async function back() {
	busy.value = "back";
	error.value = "";
	const mine = alive;
	try {
		await handBackOnce();
		mode.value = "watch";
		if (mine !== alive) return;
		resetReconnect();
		url.value = await link("watch");
	} catch (e) {
		if (mine === alive) error.value = errMessage(e);
	} finally {
		busy.value = "";
	}
}

// The page is another origin: its content cannot be read. A page that loaded and does not say
// "open" in time (a used or stale link) is replaced; that counts as one try.
function onLoad() {
	clearTimeout(openTimer);
	if (!url.value) return;
	const mine = alive;
	openTimer = setTimeout(() => {
		openTimer = null;
		if (mine !== alive || busy.value === "close") return;
		clearTimeout(stableTimer);
		reconnect(true);
	}, OPEN_WAIT_MS);
}

// One listener for the whole life of the open window: a new link (take, hand back, a
// reconnect) keeps it, only closing the window removes it.
function listen() {
	if (listening) return;
	window.addEventListener("message", onViewMessage);
	listening = true;
}
function unlisten() {
	window.removeEventListener("message", onViewMessage);
	listening = false;
}

// A new link of the person's own choice (take, hand back) or a new window: counters and
// timers start again; the listener stays.
function resetReconnect() {
	clearTimeout(retryTimer);
	clearTimeout(stableTimer);
	clearTimeout(openTimer);
	retryTimer = stableTimer = openTimer = null;
	tries = 0;
	stopped.value = false;
}

// The viewer page is another origin: only its own message, from this frame, counts.
function viewOrigin() {
	try {
		return new URL(url.value, window.location.href).origin;
	} catch {
		return "";
	}
}
function onViewMessage(event) {
	const win = frame.value && frame.value.contentWindow;
	if (!url.value || !win || event.source !== win || event.origin !== viewOrigin()) return;
	const d = event.data;
	if (!d || d.type !== VIEW_MESSAGE) return;
	if (d.state === "open") {
		// the screen is connected: the link is good; a connection that stays up resets the tries
		clearTimeout(openTimer);
		clearTimeout(stableTimer);
		openTimer = null;
		stableTimer = setTimeout(() => (tries = 0), STABLE_MS);
		return;
	}
	if (d.state !== "closed") return;
	if (busy.value === "close") return; // the person is closing the box: nothing to bring back
	clearTimeout(stableTimer);
	clearTimeout(openTimer);
	openTimer = null;
	reconnect();
}

// Ask for a new link in the same mode and swap the frame; five tries with growing waits
// (now: at once, the load already waited for its "open"). One request at a time.
function reconnect(now = false) {
	if (retryTimer || swapping) return;
	if (tries >= RETRY_WAITS_MS.length) {
		stopped.value = true;
		return;
	}
	const mine = alive;
	const wait = RETRY_WAITS_MS[tries++];
	if (now) {
		swapLink(mine);
		return;
	}
	retryTimer = setTimeout(() => {
		retryTimer = null;
		swapLink(mine);
	}, wait);
}

async function swapLink(mine) {
	if (mine !== alive) return;
	swapping = true;
	let failed = null;
	try {
		const next = await link(mode.value);
		if (mine === alive) url.value = next;
	} catch (e) {
		failed = e;
	} finally {
		swapping = false;
	}
	if (!failed || mine !== alive) return;
	if (await computerIsClosed(failed)) return;
	reconnect();
}

// The new-link call can fail because the computer is gone: then the existing closed state
// shows (a toast and the window closes) and nothing retries.
async function computerIsClosed(e) {
	let gone = /closed/i.test(errMessage(e));
	if (!gone) {
		try {
			gone = (await api.getComputer(props.agent.name)).state !== "ready";
		} catch {
			gone = false;
		}
	}
	if (gone) {
		mode.value = "watch";
		toast.error("The computer was closed.");
		finish();
	}
	return gone;
}

function retryNow() {
	tries = 0;
	stopped.value = false;
	reconnect();
}

async function readCard() {
	if (!props.modelValue || busy.value) return;
	try {
		const info = await api.getComputer(props.agent.name);
		if (info.state !== "ready") {
			mode.value = "watch"; // nothing to hand back
			toast.error("The computer was closed.");
			finish();
		} else if (info.control !== "person" && mode.value === "control") {
			// handed back somewhere else: this window only watches again
			mode.value = "watch";
			notice.value = CONTROL_RETURNED;
			url.value = await link("watch");
		}
	} catch {
		// a failed read keeps the window as it is; the next one tries again
	}
}
function startPolling() {
	stopPolling();
	timer = setInterval(readCard, POLL_MS);
}
function stopPolling() {
	if (timer) clearInterval(timer);
	timer = null;
}

function finish() {
	alive++;
	stopPolling();
	resetReconnect();
	unlisten();
	url.value = "";
	emit("update:modelValue", false);
	emit("closed");
}

// Closing the window: hand control back first, so the agent never waits on a closed window.
// The X can ask twice (its own click and the dialog's update event): one close, one hand back.
function requestClose() {
	if (!closing) closing = closeWindow().finally(() => (closing = null));
	return closing;
}

async function closeWindow() {
	if (mode.value === "control") {
		try {
			await handBackOnce();
			toast.success("Handed back. The agent carries on.");
		} catch {
			// the window closes all the same, but the person is told the agent may still wait
			toast.error(HAND_BACK_FAILED);
		}
		mode.value = "watch";
	}
	finish();
}

async function closeComputerNow() {
	busy.value = "close";
	emit("closing");
	try {
		await api.closeComputer(props.agent.name);
		mode.value = "watch";
		finish();
	} catch (e) {
		error.value = errMessage(e);
		confirmClose.value = false;
	} finally {
		busy.value = "";
	}
}

watch(
	() => props.modelValue,
	(on) => {
		if (on) open();
		else {
			alive++;
			stopPolling();
			resetReconnect();
			unlisten();
		}
	},
	{ immediate: true }
);
onBeforeUnmount(() => {
	alive++;
	stopPolling();
	resetReconnect();
	unlisten();
	// the page left while holding control: best effort, the agent is not left waiting
	if (mode.value === "control") {
		handBackOnce().catch(() => toast.error(HAND_BACK_FAILED));
	}
});
</script>
