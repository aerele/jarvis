import fs from "node:fs";
import { computed, nextTick, ref } from "vue";
import { describe, expect, it, vi } from "vitest";

// Text typed while a reply runs is held on the page and sent when the reply ends. These run the
// ACTUAL ChatView source (canSteer, holdMessage, cancelHeld, flushHeld), as ChatView.recoveringRow.spec.js does.
const source = fs.readFileSync("src/views/ChatView.vue", "utf8");
const gateSrc = source.slice(
	source.indexOf("const heldMessage = ref(null);"),
	source.indexOf("// A parked write's Confirm")
);
const fnStart = source.indexOf("// Hold the box's text while a reply runs");
const fnSrc = source.slice(fnStart, source.indexOf("async function send(textArg, resendAck) {"));

function harness({ busy = true, text = "also do X" } = {}) {
	const state = {
		computed,
		ref,
		nextTick,
		booting: ref(false),
		busy: ref(busy),
		currentId: ref("A"),
		input: ref(text),
		pendingFiles: ref([]),
		armedSkill: ref(""),
		compacting: ref(false),
		suspendedNotice: ref(""),
		holdActive: ref(false),
		chatBlocked: ref(false),
		online: ref(true),
		noAiConnected: ref(false),
		voiceSendBlockReason: ref(""),
		send: vi.fn(),
		scrollBottom: vi.fn(),
		api: { steerMessage: vi.fn(), sendMessage: vi.fn() },
	};
	const fns = new Function(
		...Object.keys(state),
		gateSrc +
			"\n" +
			fnSrc +
			"\nreturn { canSteer, heldMessage, holdMessage, cancelHeld, flushHeld };"
	)(...Object.values(state));
	return { state, ...fns };
}

describe("canSteer", () => {
	it("is on only while a reply runs and the box has text", () => {
		expect(harness().canSteer.value).toBe(true);
		expect(harness({ busy: false }).canSteer.value).toBe(false);
		expect(harness({ text: "  " }).canSteer.value).toBe(false);
	});

	it("is off with a file or a skill, which a held message cannot carry", () => {
		const a = harness();
		a.state.pendingFiles.value = [{ file_url: "/f" }];
		expect(a.canSteer.value).toBe(false);
		const b = harness();
		b.state.armedSkill.value = "summarise";
		expect(b.canSteer.value).toBe(false);
	});
});

describe("held message", () => {
	it("is held locally with no server call and the box is cleared", () => {
		const h = harness();
		h.holdMessage();
		expect(h.heldMessage.value).toEqual({ conversation: "A", text: "also do X" });
		expect(h.state.input.value).toBe("");
		expect(h.state.send).not.toHaveBeenCalled();
		expect(h.state.api.sendMessage).not.toHaveBeenCalled();
		expect(h.state.api.steerMessage).not.toHaveBeenCalled();
	});

	it("a second Send joins the held one with a newline", () => {
		const h = harness();
		h.holdMessage();
		h.state.input.value = "and Y";
		h.holdMessage();
		expect(h.heldMessage.value.text).toBe("also do X\nand Y");
	});

	it("Cancel drops it, so nothing is sent when the reply ends", () => {
		const h = harness();
		h.holdMessage();
		h.cancelHeld();
		h.flushHeld();
		expect(h.heldMessage.value).toBeNull();
		expect(h.state.send).not.toHaveBeenCalled();
	});

	it("goes through the box and the normal send when the reply ends", () => {
		// Break caught: a held send that is then refused loses the text (it must sit in the box).
		const h = harness();
		h.holdMessage();
		h.flushHeld();
		expect(h.state.input.value).toBe("also do X");
		expect(h.state.send).toHaveBeenCalledWith();
		expect(h.heldMessage.value).toBeNull();
	});

	it("sends the held text directly when the person typed something new meanwhile", () => {
		const h = harness();
		h.holdMessage();
		h.state.input.value = "a newer draft";
		h.flushHeld();
		expect(h.state.send).toHaveBeenCalledWith("also do X");
		expect(h.state.input.value).toBe("a newer draft");
	});

	it("is dropped, not sent, when the conversation changed", () => {
		const h = harness();
		h.holdMessage();
		h.state.currentId.value = "B";
		h.flushHeld();
		expect(h.state.send).not.toHaveBeenCalled();
	});
});
