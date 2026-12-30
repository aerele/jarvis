import { test } from "node:test";
import assert from "node:assert/strict";
import {
	notificationOptions,
	parsePush,
	pickClient,
	routerPath,
	watchingSameChat,
} from "./swPush.js";

test("parsePush keeps the server's message and refuses links outside the app", () => {
	const msg = parsePush(
		JSON.stringify({
			title: "Jarvis finished",
			body: "Revenue",
			url: "/jarvis-mobile/c/c1",
			tag: "c1",
		})
	);
	assert.deepEqual(msg, {
		title: "Jarvis finished",
		body: "Revenue",
		url: "/jarvis-mobile/c/c1",
		tag: "c1",
	});
	assert.equal(
		parsePush(JSON.stringify({ url: "https://evil.test/" })).url,
		"/jarvis-mobile/notifications"
	);
	assert.equal(
		parsePush(JSON.stringify({ url: "/app/user" })).url,
		"/jarvis-mobile/notifications"
	);
});

test("parsePush survives an empty or broken payload", () => {
	assert.deepEqual(parsePush(""), {
		title: "Jarvis",
		body: "",
		url: "/jarvis-mobile/notifications",
		tag: "jarvis",
	});
	assert.equal(parsePush("{not json").title, "Jarvis");
});

test("notificationOptions carries the link and replaces by tag", () => {
	const o = notificationOptions(
		parsePush(JSON.stringify({ url: "/jarvis-mobile/c/c1", tag: "c1", body: "b" }))
	);
	assert.equal(o.tag, "c1");
	assert.equal(o.renotify, true);
	assert.deepEqual(o.data, { url: "/jarvis-mobile/c/c1" });
	assert.equal(o.silent, false);
	const quiet = notificationOptions(parsePush("{}"), true);
	assert.equal(quiet.silent, true);
	assert.equal(quiet.renotify, false);
});

test("routerPath maps a notification url onto the app router", () => {
	assert.equal(routerPath("/jarvis-mobile/c/c1"), "/c/c1");
	assert.equal(routerPath("https://site.test/jarvis-mobile"), "/");
	assert.equal(routerPath("/app"), "/");
});

test("only a focused, visible window on the same chat makes it quiet", () => {
	const at = (url, visible = true, focused = true) => ({
		url: `https://s.test${url}`,
		visibilityState: visible ? "visible" : "hidden",
		focused,
	});
	assert.equal(watchingSameChat([at("/jarvis-mobile/c/c1")], "/jarvis-mobile/c/c1"), true);
	assert.equal(watchingSameChat([at("/jarvis-mobile/c/c2")], "/jarvis-mobile/c/c1"), false);
	assert.equal(
		watchingSameChat([at("/jarvis-mobile/c/c1", false)], "/jarvis-mobile/c/c1"),
		false
	);
	assert.equal(
		watchingSameChat([at("/jarvis-mobile/c/c1", true, false)], "/jarvis-mobile/c/c1"),
		false
	);
});

test("pickClient reuses a window already in the app", () => {
	const desk = { url: "https://s.test/app" };
	const app = { url: "https://s.test/jarvis-mobile/chats" };
	assert.equal(pickClient([desk, app]), app);
	assert.equal(pickClient([desk]), null);
});
