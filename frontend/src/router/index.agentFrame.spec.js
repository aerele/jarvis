import fs from "node:fs";
import { describe, expect, it } from "vitest";

// Both chat routes render the Agents frame, which renders ChatView (adding the strip and the panel
// only for an agent thread). Read from source: importing the router pulls in the whole chat view.
const source = fs.readFileSync("src/router/index.js", "utf8");

describe("chat routes", () => {
	it("use the frame, statically (the chat is the app home)", () => {
		expect(source).toMatch(
			/import AgentThreadFrame from "@\/pages\/agents\/AgentThreadFrame\.vue";/
		);
		expect(source).toMatch(
			/path: "\/", name: "Chat", component: AgentThreadFrame, meta: \{ chat: true \}/
		);
		expect(source).toMatch(
			/path: "\/c\/:id", name: "Conversation", component: AgentThreadFrame, meta: \{ chat: true \}/
		);
	});

	it("no longer mount ChatView directly", () => {
		expect(source).not.toMatch(/component: ChatView/);
	});
});
