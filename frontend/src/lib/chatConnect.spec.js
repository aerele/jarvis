import { describe, it, expect } from "vitest";
import { parseConnect } from "./chatConnect.js";
import { stripBlocks } from "./chatBlocks.js";

const fence = (body) => "Needs Gmail.\n\n```jarvis-connect\n" + body + "\n```\n";

describe("parseConnect", () => {
	it("reads the app key and the block is cut from the shown text", () => {
		const text = fence('{"app": "Gmail"}');
		expect(parseConnect(text)).toEqual({ app: "gmail" });
		expect(stripBlocks(text)).toBe("Needs Gmail.");
	});
	it("ignores bad JSON, a missing app and a key that is not a plain word", () => {
		expect(parseConnect(fence("{not json"))).toBeNull();
		expect(parseConnect(fence("{}"))).toBeNull();
		expect(parseConnect(fence('{"app": "/?settings=connectors"}'))).toBeNull();
		expect(parseConnect("no block here")).toBeNull();
	});
});
