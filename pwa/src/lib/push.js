import { reactive } from "vue";
import * as api from "../api";
import { isIosSafari, isStandalone } from "../install";
import { prefs } from "./prefs";

// Web Push: keeps this browser's push subscription in step with the two
// notification switches in Settings (jarvis/mobile/push.py sends; sw.js shows).
// `active` is true once the server holds a subscription for this browser; the open
// app then leaves notifying to the push, so nothing buzzes twice.
export const pushState = reactive({ active: false });

export function pushSupported(win = window) {
	return (
		!!win.isSecureContext &&
		"serviceWorker" in win.navigator &&
		"PushManager" in win &&
		"Notification" in win
	);
}

// iPhone Safari only offers push to an app added to the Home Screen.
export function needsHomeScreen() {
	return isIosSafari() && !isStandalone();
}

// The endpoint this browser last saved on the server. When the browser hands out a
// new one (a re-subscribe, a key change), the old row is removed, or the phone would
// get every notification twice.
const LAST_KEY = "jarvis.push.endpoint";

// One sync at a time: app start and a Settings switch can fire together, and two
// overlapping subscribes would race each other.
let running = Promise.resolve();
export function syncPush() {
	running = running.catch(() => {}).then(runSync);
	return running;
}

/**
 * Subscribe, update or unsubscribe to match the switches. Safe to call often (on
 * app start, after a switch): browsers rotate endpoints, and the server call is
 * idempotent. Throws when turning on fails, so the switch can say so.
 */
async function runSync() {
	if (!pushSupported() || Notification.permission !== "granted") {
		pushState.active = false;
		return;
	}
	const reg = await workerReady();
	if (!reg) return;
	let sub = await reg.pushManager.getSubscription();
	if (!prefs.notifyDone && !prefs.notifyDecision) {
		if (sub) await forget(sub);
		pushState.active = false;
		return;
	}
	const { public_key: key } = await api.getPushConfig();
	// A subscription made with another key (the site's keys were replaced) never delivers.
	if (sub && !sameKey(sub.options?.applicationServerKey, key)) {
		await sub.unsubscribe().catch(() => {});
		sub = null;
	}
	if (!sub) {
		sub = await reg.pushManager.subscribe({
			userVisibleOnly: true,
			applicationServerKey: fromBase64Url(key),
		});
	}
	await api.savePushSubscription(sub.toJSON(), prefs);
	const previous = readLast();
	if (previous && previous !== sub.endpoint) {
		await api.removePushSubscription(previous).catch(() => {});
	}
	writeLast(sub.endpoint);
	pushState.active = true;
}

/** On sign-out: the next person on this browser must not get this one's pushes. */
export async function dropPush() {
	pushState.active = false;
	if (!pushSupported()) return;
	const reg = await workerReady();
	const sub = reg && (await reg.pushManager.getSubscription());
	if (sub) await forget(sub);
}

/** Opening a chat clears its notifications (finished, needs approval) from the tray. */
export async function clearChatNotifications(conversation) {
	if (!conversation || !pushSupported()) return;
	const reg = await workerReady(1000);
	const shown = reg ? await reg.getNotifications() : [];
	for (const n of shown) if (n.tag.endsWith(`:${conversation}`)) n.close();
}

async function forget(sub) {
	await api.removePushSubscription(sub.endpoint).catch(() => {});
	await sub.unsubscribe().catch(() => {});
	writeLast("");
}

function readLast() {
	try {
		return localStorage.getItem(LAST_KEY) || "";
	} catch {
		return "";
	}
}

function writeLast(endpoint) {
	try {
		if (endpoint) localStorage.setItem(LAST_KEY, endpoint);
		else localStorage.removeItem(LAST_KEY);
	} catch {
		/* private mode: the server prunes a dead row on its next send anyway */
	}
}

// navigator.serviceWorker.ready never settles without a worker (dev server), so give up.
function workerReady(ms = 5000) {
	return Promise.race([
		navigator.serviceWorker.ready,
		new Promise((resolve) => setTimeout(() => resolve(null), ms)),
	]);
}

export function fromBase64Url(text) {
	const b64 = (text + "=".repeat((4 - (text.length % 4)) % 4))
		.replace(/-/g, "+")
		.replace(/_/g, "/");
	return Uint8Array.from(atob(b64), (c) => c.charCodeAt(0));
}

export function sameKey(buffer, text) {
	if (!buffer) return false;
	const a = new Uint8Array(buffer);
	const b = fromBase64Url(text);
	return a.length === b.length && a.every((v, i) => v === b[i]);
}
