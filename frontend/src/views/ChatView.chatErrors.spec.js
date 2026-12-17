import fs from "node:fs";
import { describe, expect, it } from "vitest";

// ChatView is too large to mount; these pin the wiring the unit specs cannot see.
const src = fs.readFileSync("src/views/ChatView.vue", "utf8");
const fn = (name) => src.slice(src.indexOf(`function ${name}(`), src.indexOf("\n}", src.indexOf(`function ${name}(`)));

describe("chat errors wiring (E1-E3)", () => {
	// Break: the stopped or cancelled row loses its resend button.
	it("stopped and cancelled replies offer Send again that resends the question", () => {
		expect(src).toContain("data-stopped-note");
		expect(src.match(/data-act="send-again"/g)).toHaveLength(2);
		expect(src).toContain("Your waiting message was cancelled.");
		expect(fn("sendAgain")).toContain("send(text)");
	});
	// Break: the offline banner stops following the browser's events.
	it("tracks online and offline events for the offline banner", () => {
		expect(src).toContain('window.addEventListener("online", setOnline)');
		expect(src).toContain('window.addEventListener("offline", setOnline)');
		expect(src).toContain("offline: !online.value");
	});
	// Break: a red banner leaves the reply box usable, or Enter sends past it.
	it("a blocking banner disables the box, Send, steer and the Enter path", () => {
		expect(src).toContain("chatBlocked ||");
		expect(fn("send") + src.slice(src.indexOf("async function send("), src.indexOf("async function send(") + 1500)).toContain("if (chatBlocked.value) return;");
		expect(src.match(/!chatBlocked\.value/g).length).toBeGreaterThanOrEqual(2);
	});
	// Break: error toasts stop being announced as alerts, or the toast text fades too fast.
	it("toasts use the shared lifetime and role", () => {
		expect(src).toContain(":role=\"toastRole(n.type)\"");
		expect(src).toContain("toastLifetime({ type: opts.type, action: opts.action");
	});
	// Break: the banner shell goes back to the amber/blue Banner.
	it("the composer chain uses ChatBanner, one at a time", () => {
		const chain = src.slice(src.indexOf('banner?.key === \'offline\''), src.indexOf('name="agent-sync-note"'));
		expect(chain).not.toContain("<Banner");
		expect(chain).not.toContain('class="jv-btn');
	});
});
