import { describe, expect, it, vi, beforeEach } from "vitest";
import { ref } from "vue";

const api = vi.hoisted(() => ({ getApprovalCard: vi.fn() }));
vi.mock("@/api/approvals", () => api);

import { useRoutineChatCard } from "./useRoutineChatCard";

const open = { request: "AR-1", open: 1, busy: 0 };
const setup = (id = "C1", working = false) => {
	const currentId = ref(id);
	const w = ref(working);
	return { currentId, w, chat: useRoutineChatCard(currentId, w) };
};

beforeEach(() => api.getApprovalCard.mockReset().mockResolvedValue({ ok: true, data: open }));

describe("useRoutineChatCard", () => {
	// Break: normal chats start asking for a card on every open and every settle.
	it("asks once for a routine_task chat and never for a normal chat", async () => {
		const { chat } = setup();
		await chat.setTask("C1", false);
		await chat.refresh();
		expect(api.getApprovalCard).not.toHaveBeenCalled();
		await chat.setTask("C1", true);
		expect(api.getApprovalCard).toHaveBeenCalledTimes(1);
		expect(api.getApprovalCard).toHaveBeenCalledWith({ conversation: "C1" });
		expect(chat.shown.value).toBe(true);
	});

	// Break: the card of a chat the person left shows in the chat they moved to.
	it("drops an answer that arrives after the person left the chat", async () => {
		let release;
		api.getApprovalCard.mockReturnValue(new Promise((r) => (release = r)));
		const { chat, currentId } = setup();
		const pending = chat.setTask("C1", true);
		currentId.value = "C2";
		await chat.setTask("C2", false);
		release({ ok: true, data: open });
		await pending;
		expect(chat.card.value).toBe(null);
		expect(chat.shown.value).toBe(false);
	});

	// Break: single cards of the task chat are answerable while the card waits, and the
	// refused confirm shows; a sign-in card must stay.
	it("hides single cards while the card waits, is made or the agent works, but not computer_act", async () => {
		const { chat, w } = setup();
		await chat.setTask("C1", true);
		expect(chat.hides({ tool: "create_doc" })).toBe(true);
		expect(chat.hides({ tool: "jarvis__computer_act" })).toBe(false);
		api.getApprovalCard.mockResolvedValue({
			ok: true,
			data: { request: "AR-1", open: 0, busy: 0 },
		});
		await chat.refresh();
		expect(chat.hides({ tool: "create_doc" })).toBe(false);
		w.value = true;
		expect(chat.hides({ tool: "create_doc" })).toBe(true);
		const normal = setup("N1").chat;
		await normal.setTask("N1", false);
		expect(normal.hides({ tool: "create_doc" })).toBe(false);
	});
});
