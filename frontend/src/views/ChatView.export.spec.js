import fs from "node:fs";
import { describe, expect, it } from "vitest";

// ChatView is too large to mount here: the header's More menu is read from its source. The Download
// rows themselves (labels, one download at a time, disabled without a chat) are
// composables/useConversationExport.spec.js.
const source = fs.readFileSync("src/views/ChatView.vue", "utf8");

describe("ChatView More menu", () => {
	it("is the one header menu and carries the Download submenu", () => {
		expect(source).toMatch(/<Dropdown :options="moreMenuOptions" placement="right">/);
		const at = source.indexOf("const moreMenuOptions = computed");
		expect(source.slice(at, source.indexOf("\n});", at))).toContain(
			"downloadMenuOption.value"
		);
	});
});
