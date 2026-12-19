// New-chat warm-up (jarvis/chat/new_chat_warmup.py): while the server warms a fresh
// chat's agent session, the view shows <NewChatLoader> and locks the composer. The
// lock lifts when the chat is ready, or after UNLOCK_MS so nobody is stuck; a message
// sent after that waits server-side for the warm-up to end.
// A NEW agent's first chat opens before the agent is on the runtime: the server answers
// "syncing" (and "pushed" once the push job runs). The loader then shows stage lines, and the
// composable asks `start` (idempotent: it claims the warm-up itself if the server's own start
// was missed) until the answer changes to "warming". The agent composer is never locked.
import { computed, ref } from "vue";
import { call } from "frappe-ui";
import { warmStages } from "@/lib/agentWarmup";

const UNLOCK_MS = 15000;
const POLL_MS = 1000;
const SYNC_POLL_MS = 4000; // while the agent syncs: the realtime event is the fast path
const GIVE_UP_MS = 45000;
const SYNC_GIVE_UP_MS = 180000; // the agent frame reports a sync that never lands
const FINISH_MS = 1900; // the last skill drops in and the star pops before the welcome shows
const PENDING_MAX_MS = 2000;
const PREVIEW_MS = 12000; // ?warmpreview=1: long enough to watch every chip drop in
// Once this site answers "off", later new chats skip the blank pending frame.
let siteOff = false;

export function useNewChatWarmup(currentId) {
	const convId = ref(null);
	const phase = ref("off"); // off | pending | warming | finishing
	const slow = ref(false);
	// {pushed} once the server has said "syncing" for this chat; null for an ordinary warm-up.
	const syncInfo = ref(null);
	const syncing = ref(false); // the agent's first push has not landed yet
	let token = 0;
	let timers = [];
	let startedAt = 0;
	let syncSince = 0;

	const mine = computed(() => !!convId.value && convId.value === currentId.value);
	// pending: waiting for start's answer. The view shows a blank centre, not the
	// welcome, so the welcome never flashes before the loader.
	const pending = computed(() => mine.value && phase.value === "pending");
	const showLoader = computed(
		() => mine.value && (phase.value === "warming" || phase.value === "finishing")
	);
	const locked = computed(
		() => mine.value && (phase.value === "pending" || phase.value === "warming") && !slow.value
	);
	const finishing = computed(() => phase.value === "finishing");
	// The loader's stage lines: only when this chat began while its agent was syncing.
	const stages = computed(() =>
		syncInfo.value
			? warmStages({
					pushed: syncInfo.value.pushed,
					syncing: syncing.value,
					done: finishing.value,
			  })
			: []
	);

	async function begin(id) {
		stop();
		convId.value = id;
		const my = token;
		if (!siteOff) {
			phase.value = "pending";
			later(() => phase.value === "pending" && (phase.value = "off"), PENDING_MAX_MS, my);
		}
		try {
			const res = await call("jarvis.chat.new_chat_warmup.start", { conversation: id });
			if (my !== token) return;
			if (res?.state === "off") siteOff = true;
			apply(res?.state, my);
		} catch {
			// No warm-up is just a normal, colder chat.
			if (my === token) phase.value = "off";
		}
	}

	// Design check only: play the loader for a set time with no server call.
	function preview(id, ms = PREVIEW_MS) {
		stop();
		convId.value = id;
		const my = token;
		phase.value = "warming";
		startedAt = Date.now();
		later(() => finish(my), ms, my);
	}

	function apply(state, my, res = {}) {
		if (state === "syncing") {
			// Waiting on the agent's first push: the loader shows, the warm-up clock does not run.
			if (!syncing.value) syncSince = Date.now();
			syncInfo.value = { pushed: !!res.pushed };
			syncing.value = true;
			phase.value = "warming";
			tick(my, SYNC_POLL_MS);
			return;
		}
		if (state !== "warming") return finish(my);
		if (syncing.value) {
			// The push landed: the warm-up has its own time to give up from now.
			syncing.value = false;
			startedAt = Date.now();
		}
		if (phase.value !== "warming") {
			phase.value = "warming";
			startedAt = Date.now();
			later(() => (slow.value = true), UNLOCK_MS, my);
		}
		tick(my, POLL_MS);
	}

	// One pending poll at a time, so a nudge never starts a second chain beside the timer.
	let pollTimer = null;
	function tick(my, ms) {
		clearTimeout(pollTimer);
		pollTimer = setTimeout(() => my === token && poll(my), ms);
		timers.push(pollTimer);
	}

	async function poll(my) {
		const over = syncing.value
			? Date.now() - syncSince > SYNC_GIVE_UP_MS
			: Date.now() - startedAt > GIVE_UP_MS;
		if (over) return finish(my);
		try {
			// While syncing, `start` (idempotent) is asked: it claims the warm-up itself when
			// the server's own start at the push was missed.
			const res = await call(
				"jarvis.chat.new_chat_warmup." + (syncing.value ? "start" : "status"),
				{
					conversation: convId.value,
				}
			);
			if (my === token) apply(res?.state, my, res);
		} catch {
			finish(my);
		}
	}

	// The agent's sync finished (realtime event): ask now instead of at the next tick.
	function nudge() {
		if (!syncing.value || !convId.value) return;
		clearTimeout(pollTimer);
		poll(token);
	}

	function finish(my) {
		syncing.value = false;
		if (phase.value === "pending") phase.value = "off";
		if (phase.value !== "warming") return;
		phase.value = "finishing";
		later(() => (phase.value = "off"), FINISH_MS, my);
	}

	function later(fn, ms, my) {
		timers.push(setTimeout(() => my === token && fn(), ms));
	}

	function stop() {
		token += 1;
		timers.forEach(clearTimeout);
		timers = [];
		phase.value = "off";
		slow.value = false;
		syncing.value = false;
		syncInfo.value = null;
	}

	return { begin, preview, stop, nudge, pending, showLoader, locked, slow, finishing, stages };
}
