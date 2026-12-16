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
	// Break: the thread paints streamed text, or keeps the old step list / Worked row, or the
	// loader row stops being one stable row.
	it("C-20: the reply row takes working + word, paints no streamed text, mounts no step list", () => {
		expect(src).toContain(':working="isWorkingRow(m)"');
		expect(src).toContain(':word="loaderWordFor(m)"');
		expect(src).toMatch(/\|\| isWorkingRow\(m\)\s*\? ''/);
		expect(src).not.toContain("v-for=\"item in activityDetailsFor(m)\"");
		expect(src).not.toContain('<template #details>');
	});
});
