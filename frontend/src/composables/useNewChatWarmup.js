// New-chat warm-up (jarvis/chat/new_chat_warmup.py): while the server warms a fresh
// chat's agent session, the view shows <NewChatLoader> and locks the composer. The
// lock lifts when the chat is ready, or after UNLOCK_MS so nobody is stuck; a message
// sent after that waits server-side for the warm-up to end.
import { computed, ref } from "vue";
import { call } from "frappe-ui";

const UNLOCK_MS = 15000;
const POLL_MS = 1000;
const GIVE_UP_MS = 45000;
const FINISH_MS = 1900; // the last skill drops in and the star pops before the welcome shows
const PENDING_MAX_MS = 2000;
const PREVIEW_MS = 12000; // ?warmpreview=1: long enough to watch every chip drop in
// Once this site answers "off", later new chats skip the blank pending frame.
let siteOff = false;

export function useNewChatWarmup(currentId) {
	const convId = ref(null);
	const phase = ref("off"); // off | pending | warming | finishing
	const slow = ref(false);
	let token = 0;
	let timers = [];
	let startedAt = 0;

	const mine = computed(() => !!convId.value && convId.value === currentId.value);
	// pending: waiting for start's answer. The view shows a blank centre, not the
	// welcome, so the welcome never flashes before the loader.
	const pending = computed(() => mine.value && phase.value === "pending");
	const showLoader = computed(() => mine.value && (phase.value === "warming" || phase.value === "finishing"));
	const locked = computed(() => mine.value && (phase.value === "pending" || phase.value === "warming") && !slow.value);
	const finishing = computed(() => phase.value === "finishing");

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

	function apply(state, my) {
		if (state !== "warming") return finish(my);
		if (phase.value !== "warming") {
			phase.value = "warming";
			startedAt = Date.now();
			later(() => (slow.value = true), UNLOCK_MS, my);
		}
		later(() => poll(my), POLL_MS, my);
	}

	async function poll(my) {
		if (Date.now() - startedAt > GIVE_UP_MS) return finish(my);
		try {
			const res = await call("jarvis.chat.new_chat_warmup.status", { conversation: convId.value });
			if (my === token) apply(res?.state, my);
		} catch {
			finish(my);
		}
	}

	function finish(my) {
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
	}

	return { begin, preview, stop, pending, showLoader, locked, slow, finishing };
}
