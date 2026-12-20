// Push handling for the service worker (sw.js), kept free of worker globals so it is
// tested in node. The server's message is {title, body, url, tag, kind}
// (jarvis/mobile/push_message.py).

const APP = "/jarvis-mobile";
const ICON = "/assets/jarvis/manifest/icon-192.png?v=2";

/** The message from a push event's payload text, or a safe default. */
export function parsePush(text) {
	let m = {};
	try {
		m = JSON.parse(text || "{}") || {};
	} catch {
		m = {};
	}
	const url =
		typeof m.url === "string" && m.url.startsWith(`${APP}/`) ? m.url : `${APP}/notifications`;
	return {
		title: String(m.title || "Jarvis"),
		body: String(m.body || ""),
		url,
		tag: String(m.tag || m.kind || "jarvis"),
	};
}

/** showNotification options. renotify: a newer update to the same chat buzzes again,
 * unless `quiet` (the chat is on screen). */
export function notificationOptions(msg, quiet = false) {
	return {
		body: msg.body,
		tag: msg.tag,
		renotify: !quiet,
		silent: quiet,
		icon: ICON,
		// No badge: Android draws it as a white mask, and a full-colour icon becomes a square.
		data: { url: msg.url },
	};
}

/** The app path for the router, from a notification's absolute or relative url. */
export function routerPath(url) {
	const path = new URL(url, "https://x.invalid").pathname;
	return path.startsWith(APP) ? path.slice(APP.length) || "/" : "/";
}

/**
 * True when the person is looking at that very chat: the open app shows the reply
 * live, so the notification goes out silent. It is never skipped: every push must
 * show one (userVisibleOnly), and iOS cancels subscriptions that don't.
 */
export function watchingSameChat(clients, url) {
	return clients.some(
		(c) => c.visibilityState === "visible" && c.focused && new URL(c.url).pathname === url
	);
}

/** The window to reuse for a tap: one already showing the app, if any. */
export function pickClient(clients) {
	return clients.find((c) => new URL(c.url).pathname.startsWith(APP)) || null;
}
