// Source-pinned: while a chat's messages load, the column shows the skeleton, never the welcome
// hero or a blank column. (ChatView is too large to mount in a spec.)
import { describe, it, expect } from "vitest";
import fs from "fs";
import path from "path";

const src = fs.readFileSync(path.resolve(__dirname, "ChatView.vue"), "utf8");

describe("ChatView loading skeleton", () => {
	it("the skeleton sits in the booting branch, ahead of every welcome branch", () => {
		const boot = src.indexOf('v-if="booting"');
		const skel = src.indexOf("<ThreadSkeleton", boot);
		const hero = src.indexOf('v-else-if="showWelcome && agentMode"');
		expect(boot).toBeGreaterThan(-1);
		expect(skel).toBeGreaterThan(boot);
		expect(skel).toBeLessThan(hero);
	});
	it("the hero can never show while booting", () => {
		expect(src).toMatch(/const showWelcome = computed\(\s*\(\) =>\s*!booting\.value &&/);
	});
	it("only a chat with an id to open gets the skeleton; the new-chat home keeps its spinner", () => {
		expect(src).toContain('v-if="expectsThread && bootSkeleton.visible.value"');
		expect(src).toContain('v-else-if="!expectsThread"');
		expect(src).toContain("route.params.id) return true");
		expect(src).toContain('localStorage.getItem("jarvis-last-conv")');
	});
	it("the gate never delays `booting` (the composer is gated on it)", () => {
		expect(src).toContain("useSkeletonGate(() => booting.value, {");
		expect(src).not.toMatch(/hold: true/);
	});
});
