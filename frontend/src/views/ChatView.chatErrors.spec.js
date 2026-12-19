import fs from "node:fs";
import { describe, expect, it } from "vitest";

// ChatView is too large to mount; these pin the wiring the unit specs cannot see.
const src = fs.readFileSync("src/views/ChatView.vue", "utf8");
const fn = (name) =>
	src.slice(
		src.indexOf(`function ${name}(`),
		src.indexOf("\n}", src.indexOf(`function ${name}(`))
	);

describe("chat errors wiring (E1-E3)", () => {
	// Break: the stopped or cancelled row loses its resend button.
	it("stopped and cancelled replies offer Send again that resends the question", () => {
		expect(src).toContain("data-stopped-note");
		expect(src.match(/data-act="send-again"/g)).toHaveLength(2);
		expect(src).toContain("Your waiting message was cancelled.");
		expect(fn("sendAgain")).toContain("send(text)");
	});
	// Break: a stopped reply followed by a receipt or card row loses its Send again line.
	it("Send again follows the latest reply, not the last row", () => {
		expect(fn("canSendAgain")).toContain('rows[i].role === "assistant"');
		expect(src).not.toMatch(/mi === retryIdx"\s*size="sm"\s*variant="ghost"/);
	});
	// Break: the dashboard pane drifts back to its own pink card.
	it("the dashboard chat pane uses the same ReplyError card", () => {
		const pane = fs.readFileSync("src/pages/dashboards/DashboardChatPane.vue", "utf8");
		expect(pane).toContain("<ReplyError");
		expect(pane).not.toContain("text-ink-red-4");
	});
	// Break: the note above the box drifts wider than the box, or Send again drifts back to the far right.
	it("the banner column is the composer column, and Send again follows its text", () => {
		expect(src.match(/class="jv-composer-col"/g)).toHaveLength(2);
		const stopped = src.slice(
			src.indexOf("data-stopped-note"),
			src.indexOf('data-act="send-again"')
		);
		expect(stopped).not.toContain("jv-stopped-time");
		const cancelled = src.slice(
			src.indexOf("data-cancelled-note"),
			src.indexOf('data-act="send-again"', src.indexOf("data-cancelled-note"))
		);
		expect(cancelled).not.toContain("msgTime");
	});
	// Break: the offline banner stops following the browser's events.
	it("tracks online and offline events for the offline banner", () => {
		expect(src).toContain('window.addEventListener("online", setOnline)');
		expect(src).toContain('window.addEventListener("offline", setOnline)');
		expect(src).toContain("offline: !online.value");
		// Typing stays allowed offline: the box is not greyed, Send and Enter wait.
		expect(src).toContain('banner.value.key !== "offline"');
		expect(src).toContain("if (chatBlocked.value || !online.value) return;");
		expect(src).toContain("online.value &&");
		expect(src).toContain("Check your connection. What you type stays here.");
	});
	// Break: a red banner leaves the reply box usable, or Enter sends past it.
	it("a blocking banner disables the box, Send, steer and the Enter path", () => {
		expect(src).toContain("chatBlocked ||");
		expect(
			fn("send") +
				src.slice(
					src.indexOf("async function send("),
					src.indexOf("async function send(") + 1500
				)
		).toContain("if (chatBlocked.value || !online.value) return;");
		expect(src.match(/!chatBlocked\.value/g).length).toBeGreaterThanOrEqual(2);
	});
	// Break: error toasts stop being announced as alerts, or the toast text fades too fast.
	it("toasts use the shared lifetime and role", () => {
		expect(src).toContain(':role="toastRole(n.type)"');
		expect(src).toContain("toastLifetime({ type: opts.type, action: opts.action");
	});
	// Break: the banner shell goes back to the amber/blue Banner.
	it("the composer chain uses ChatBanner, one at a time", () => {
		const chain = src.slice(
			src.indexOf("banner?.key === 'offline'"),
			src.indexOf('name="agent-sync-note"')
		);
		expect(chain).not.toContain("<Banner");
		expect(chain).not.toContain('class="jv-btn');
	});
});
