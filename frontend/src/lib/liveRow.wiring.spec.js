import fs from "fs";
import path from "path";
import { describe, expect, it } from "vitest";

const src = fs.readFileSync(path.resolve(__dirname, "../views/ChatView.vue"), "utf8");

describe("ChatView hands the live turn to one row", () => {
	it("walks the thread with the shared turn key, placeholder included", () => {
		expect(src).toContain('v-for="(m, mi) in threadRows" :key="threadKey(m)"');
		expect(src).not.toContain('<StepsBox :view="inFlightView"');
	});
	it("gives the real row the placeholder's key at run:start", () => {
		expect(src).toMatch(/rowKeys\[p\.message_id\] = inflightKey\.value/);
	});
	it("shows the saved final text at run:end, not at message:enriched", () => {
		expect(src).toMatch(/settleFinalText\(currentId\.value, p\.message_id\)/);
	});
	it("a mid-turn reload keeps the streaming row", () => {
		expect(src).toContain("keepLiveRow(messages.value, page.messages, liveId)");
	});
});
