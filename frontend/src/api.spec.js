// Contract test for the api.js send path (vitest). The Action-menu / trigger
// feature rides on sendMessage forwarding a page marker to the backend; this
// pins exactly WHICH contexts cross the wire, so a future edit to the allow-list
// in sendMessage() cannot silently drop (or leak) a page marker.
import { describe, it, expect, beforeEach, vi } from "vitest";

// api.js imports `call` from frappe-ui; the ESM entry does not resolve under
// vitest, so we stub the one function it uses and read its recorded args.
vi.mock("frappe-ui", () => ({ call: vi.fn(async () => ({})) }));

import { call } from "frappe-ui";
import {
	sendMessage,
	setSidebarOrder,
	searchLink,
	tagApprovalReviewer,
	continueApprovalChat,
	untagApprovalReviewer,
	saveDraftCard,
} from "./api.js";

// The args object handed to `call("jarvis.chat.api.send_message", args)`.
function lastSendArgs() {
	const sends = call.mock.calls.filter((c) => c[0] === "jarvis.chat.api.send_message");
	return sends.length ? sends[sends.length - 1][1] : null;
}

beforeEach(() => call.mockClear());

describe("Link search field context", () => {
	it("keeps mentions and other generic callers unchanged", async () => {
		await searchLink("Item", "Demo");
		expect(call).toHaveBeenCalledWith("frappe.desk.search.search_link", {
			doctype: "Item",
			txt: "Demo",
			page_length: 8,
		});
	});
	it("forwards field constraints with the parent and field identity", async () => {
		const filters = [["Account", "company", "=", "Company A"]];
		await searchLink("Account", "Pay", 8, "Purchase Invoice", "credit_to", filters);
		expect(call).toHaveBeenCalledWith("frappe.desk.search.search_link", {
			doctype: "Account",
			txt: "Pay",
			page_length: 8,
			reference_doctype: "Purchase Invoice",
			link_fieldname: "credit_to",
			filters,
		});
	});
});

describe("saveDraftCard", () => {
	it("posts the card's token, the conversation and the edited values as JSON text", async () => {
		await saveDraftCard("tok-1", "C1", { qty: 3, logs: [{ _draft_row: 0 }] });
		expect(call).toHaveBeenCalledWith("jarvis.chat.actions_api.save_draft_card", {
			token: "tok-1",
			conversation: "C1",
			values: '{"qty":3,"logs":[{"_draft_row":0}]}',
		});
	});
	it("sends an empty object, never undefined, when nothing was changed", async () => {
		await saveDraftCard("tok-1", "", undefined);
		expect(call).toHaveBeenCalledWith("jarvis.chat.actions_api.save_draft_card", {
			token: "tok-1",
			conversation: "",
			values: "{}",
		});
	});
});

describe("sendMessage context forwarding", () => {
	it("posts to the send_message endpoint with conversation + message", async () => {
		await sendMessage("C1", "hi");
		expect(call).toHaveBeenCalledWith("jarvis.chat.api.send_message", expect.any(Object));
		const args = lastSendArgs();
		expect(args.conversation).toBe("C1");
		expect(args.message).toBe("hi");
		expect(args.context).toBeUndefined();
	});

	it("forwards a triggers page marker as a JSON string", async () => {
		await sendMessage("C1", "make a trigger", undefined, undefined, { page: "triggers" });
		const args = lastSendArgs();
		expect(typeof args.context).toBe("string");
		expect(JSON.parse(args.context)).toEqual({ page: "triggers" });
	});

	it("forwards a dashboards page marker", async () => {
		await sendMessage("C1", "build a dashboard", undefined, undefined, { page: "dashboards" });
		expect(JSON.parse(lastSendArgs().context)).toEqual({ page: "dashboards" });
	});

	it("does NOT forward an unknown page marker", async () => {
		await sendMessage("C1", "hi", undefined, undefined, { page: "bogus" });
		expect(lastSendArgs().context).toBeUndefined();
	});

	it("does NOT forward an empty context", async () => {
		await sendMessage("C1", "hi", undefined, undefined, {});
		expect(lastSendArgs().context).toBeUndefined();
	});

	it("still forwards a viewing-context doctype (regression)", async () => {
		await sendMessage("C1", "hi", undefined, undefined, {
			doctype: "Sales Invoice",
			name: "S-1",
		});
		expect(JSON.parse(lastSendArgs().context)).toMatchObject({ doctype: "Sales Invoice" });
	});

	it("still forwards the one-shot ground_wiki flag (regression)", async () => {
		await sendMessage("C1", "hi", undefined, undefined, { ground_wiki: 1 });
		expect(JSON.parse(lastSendArgs().context)).toMatchObject({ ground_wiki: 1 });
	});

	it("forwards the payment-calendar handoff capability alone, exactly", async () => {
		await sendMessage("C1", "hi", undefined, undefined, {
			handoff_pages: ["payment-calendar"],
		});
		expect(JSON.parse(lastSendArgs().context)).toEqual({
			handoff_pages: ["payment-calendar"],
		});
	});

	it("does NOT forward any other handoff_pages value as a capability", async () => {
		for (const bad of [
			["other"],
			["payment-calendar", "other"],
			[],
			"payment-calendar",
			{ 0: "payment-calendar" },
			null,
			1,
		]) {
			call.mockClear();
			await sendMessage("C1", "hi", undefined, undefined, { handoff_pages: bad });
			expect(lastSendArgs().context).toBeUndefined();
		}
	});

	it("keeps forwarding the other context keys unchanged alongside handoff_pages", async () => {
		await sendMessage("C1", "hi", undefined, undefined, {
			page: "triggers",
			handoff_pages: ["payment-calendar"],
		});
		expect(JSON.parse(lastSendArgs().context)).toEqual({
			page: "triggers",
			handoff_pages: ["payment-calendar"],
		});
	});

	it("serialises attachments and model override when given", async () => {
		await sendMessage("C1", "hi", "gpt-x", [{ file_url: "/f.png" }]);
		const args = lastSendArgs();
		expect(args.model_override).toBe("gpt-x");
		expect(JSON.parse(args.attachments)).toEqual([{ file_url: "/f.png" }]);
	});

	it("forwards a thinking level picked before the chat's first message", async () => {
		// Ninth positional argument; a brand-new chat has no conversation to save
		// the pick on, so it rides on the send (like model_override).
		await sendMessage("", "hi", "gpt-x", undefined, undefined, undefined, false, false, "low");
		const args = lastSendArgs();
		expect(args.thinking_override).toBe("low");
		expect(args.model_override).toBe("gpt-x");
	});

	it("omits thinking_override when no level was picked", async () => {
		// The server treats a present-but-empty value as "clear the level", so an
		// ordinary send must not carry the key at all.
		await sendMessage("C1", "hi");
		expect("thinking_override" in lastSendArgs()).toBe(false);
		await sendMessage(
			"C1",
			"hi",
			undefined,
			undefined,
			undefined,
			undefined,
			false,
			false,
			""
		);
		expect("thinking_override" in lastSendArgs()).toBe(false);
	});

	it("forwards the displayed confirmation-card tokens, in order, for a typed approval", async () => {
		// The server resolves a typed "confirm 2" against THIS ordered list, so the
		// wire contract must carry it verbatim - a dropped or reordered token would
		// renumber the selection and can run the wrong card. Pins the C2 binding.
		await sendMessage("C1", "confirm 2", undefined, undefined, undefined, ["tokA", "tokB"]);
		expect(JSON.parse(lastSendArgs().approval_tokens)).toEqual(["tokA", "tokB"]);
	});

	it("omits approval_tokens when there are no cards on screen", async () => {
		await sendMessage("C1", "hi", undefined, undefined, undefined, []);
		expect(lastSendArgs().approval_tokens).toBeUndefined();
	});
});

describe("setSidebarOrder", () => {
	it("posts the order as a JSON string to the user-settings endpoint", async () => {
		await setSidebarOrder({ top: ["Chat", "Dashboards"], more: ["Skills"] });
		expect(call).toHaveBeenCalledWith("jarvis.chat.user_settings_api.set_sidebar_order", {
			order: JSON.stringify({ top: ["Chat", "Dashboards"], more: ["Skills"] }),
		});
	});

	it("sends an empty object rather than undefined when called with nothing", async () => {
		await setSidebarOrder();
		expect(call).toHaveBeenCalledWith("jarvis.chat.user_settings_api.set_sidebar_order", {
			order: "{}",
		});
	});
});

describe("durable send receipts", () => {
	it("passes a stable id and unwraps only a settled result", async () => {
		const result = { ok: true, conversation_id: "A", message_id: "M", run_id: "R" };
		call.mockResolvedValueOnce({ delivery: "settled", result });
		expect(
			await sendMessage("A", "hello", null, [], null, [], false, false, null, "a".repeat(32))
		).toEqual(result);
		expect(call).toHaveBeenLastCalledWith("jarvis.chat.send_requests.send_message", {
			conversation: "A",
			message: "hello",
			request_id: "a".repeat(32),
		});
	});
	it("does not turn an unknown receipt into a retryable rejection", async () => {
		call.mockResolvedValueOnce({ delivery: "unknown" });
		await expect(
			sendMessage("A", "hello", null, [], null, [], false, false, null, "a".repeat(32))
		).rejects.toThrow("Delivery not confirmed");
	});
});

describe("approval reviewer tagging (#756)", () => {
	it("tags and untags through the dedicated endpoints, not the generic share", async () => {
		await tagApprovalReviewer("AR-1", "ja@example.com");
		expect(call).toHaveBeenLastCalledWith("jarvis.chat.approvals_api.tag_reviewer", {
			name: "AR-1",
			user: "ja@example.com",
		});
		await untagApprovalReviewer("AR-1", "ja@example.com");
		expect(call).toHaveBeenLastCalledWith("jarvis.chat.approvals_api.untag_reviewer", {
			name: "AR-1",
			user: "ja@example.com",
		});
		expect(call.mock.calls.map((c) => c[0])).not.toContain(
			"jarvis.chat.docmeta_api.toggle_share"
		);
	});
});

describe("sending a decided question to the chat", () => {
	it("calls the requester-only endpoint with the question name only", async () => {
		await continueApprovalChat("AR-1");
		expect(call).toHaveBeenLastCalledWith("jarvis.chat.approvals_api.continue_approval_chat", {
			name: "AR-1",
		});
	});
});

describe("isLapsedSession (payment transport)", () => {
	const setCookie = (v) => {
		document.cookie = `user_id=${v}; path=/`;
	};

	it("is a lapsed session on a 403 with no coded answer and a Guest cookie", async () => {
		const { isLapsedSession } = await import("./api.js");
		setCookie("Guest");
		expect(isLapsedSession(403, { exc_type: "PermissionError" })).toBe(true);
		expect(isLapsedSession(401, null)).toBe(true);
	});

	it("leaves a 403 on a live session alone: that is a real permission error", async () => {
		const { isLapsedSession } = await import("./api.js");
		setCookie("someone%40example.com");
		expect(isLapsedSession(403, { exc_type: "PermissionError" })).toBe(false);
		setCookie("Guest");
	});

	it("leaves a coded answer to the codec, even from a lapsed browser", async () => {
		const { isLapsedSession } = await import("./api.js");
		setCookie("Guest");
		expect(isLapsedSession(403, { error: { code: "BENCH_ADMIN_AUTH_FAILED" } })).toBe(false);
		expect(isLapsedSession(403, { message: { ok: false, error: { code: "X" } } })).toBe(false);
	});

	it("ignores every other status", async () => {
		const { isLapsedSession } = await import("./api.js");
		setCookie("Guest");
		expect(isLapsedSession(500, null)).toBe(false);
		expect(isLapsedSession(200, {})).toBe(false);
	});
});
