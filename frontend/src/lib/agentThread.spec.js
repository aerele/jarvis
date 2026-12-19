import { beforeEach, describe, expect, it, vi } from "vitest";
import {
	agentThread,
	clearAgentThread,
	isAgentThreadOn,
	isRootAgentThread,
	lastAgent,
	markAgentUnavailable,
	refusalLocksThread,
	openAgentThread,
	rememberAgent,
	seedAgentThread,
	syncAgentThread,
} from "./agentThread";

const LAST = "jarvis-last-conv";
const conv = (o = {}) => ({
	agent_thread: true,
	user_agent: "stock",
	user_agent_row: "UA-1",
	user_agent_name: "Stock watcher",
	...o,
});

beforeEach(() => {
	clearAgentThread();
	localStorage.clear();
});

describe("an agent the caller lost", () => {
	it("keeps the thread titled with the agent name, from the conversation title", () => {
		syncAgentThread("C1", conv({ user_agent_row: "", user_agent_name: "", title: "E2E Two" }));
		expect(agentThread).toMatchObject({
			agentThread: true,
			agentRow: "",
			agentName: "E2E Two",
		});
	});
});

describe("agentThread state", () => {
	it("starts as an ordinary chat", () => {
		expect(agentThread.agentThread).toBe(false);
		expect(isAgentThreadOn("C1")).toBe(false);
	});

	it("is on only for the conversation it was read for", () => {
		syncAgentThread("C1", conv());
		expect(isAgentThreadOn("C1")).toBe(true);
		expect(isAgentThreadOn("C2")).toBe(false);
		expect(isAgentThreadOn("")).toBe(false);
		expect(agentThread).toMatchObject({
			agentRow: "UA-1",
			agentId: "stock",
			agentName: "Stock watcher",
		});
	});

	it("an ordinary conversation turns it off", () => {
		syncAgentThread("C1", conv());
		syncAgentThread("C2", { agent_thread: false });
		expect(isAgentThreadOn("C1")).toBe(false);
		expect(isAgentThreadOn("C2")).toBe(false);
	});

	it("keeps an empty agent row: the caller can no longer use the agent", () => {
		syncAgentThread("C1", conv({ user_agent_row: "" }));
		expect(isAgentThreadOn("C1")).toBe(true);
		expect(agentThread.agentRow).toBe("");
	});

	it("seeds from a start answer before the route changes", () => {
		seedAgentThread({ conversation: "C9", agent: "UA-2", agent_id: "x", agent_name: "Ops" });
		expect(isAgentThreadOn("C9")).toBe(true);
		expect(agentThread.agentRow).toBe("UA-2");
		expect(lastAgent()).toBe("UA-2");
	});

	it("an agent that is no longer usable empties the row only", () => {
		syncAgentThread("C1", conv());
		markAgentUnavailable();
		expect(agentThread.agentRow).toBe("");
		expect(isAgentThreadOn("C1")).toBe(true);
	});

	it("locks the thread only for a deleted or unshared agent", () => {
		for (const reason of ["agent_deleted", "agent_unshared", "agent_unavailable"])
			expect(refusalLocksThread(reason)).toBe(true);
		for (const reason of [
			"agent_off",
			"agent_not_ready",
			"budget_used",
			"busy",
			"",
			undefined,
		])
			expect(refusalLocksThread(reason)).toBe(false);
	});

	it("clears everything", () => {
		syncAgentThread("C1", conv());
		agentThread.modelRef = "m";
		clearAgentThread();
		expect(agentThread).toMatchObject({ agentThread: false, conversation: "", modelRef: "" });
	});
});

describe("never the root chat's last conversation", () => {
	it("forgets a stored id that turns out to be an agent thread", () => {
		localStorage.setItem(LAST, "C1");
		syncAgentThread("C1", conv());
		expect(localStorage.getItem(LAST)).toBeNull();
	});

	it("leaves another stored id and an ordinary chat alone", () => {
		localStorage.setItem(LAST, "C0");
		syncAgentThread("C1", conv());
		expect(localStorage.getItem(LAST)).toBe("C0");
		syncAgentThread("C0", { agent_thread: false });
		expect(localStorage.getItem(LAST)).toBe("C0");
	});

	it("survives a storage that throws", () => {
		const get = vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => {
			throw new Error("blocked");
		});
		expect(() => syncAgentThread("C1", conv())).not.toThrow();
		expect(lastAgent()).toBe("");
		get.mockRestore();
	});

	it("drops a thread only on the root route", () => {
		syncAgentThread("C1", conv());
		expect(isRootAgentThread("Chat", "C1")).toBe(true);
		expect(isRootAgentThread("Conversation", "C1")).toBe(false);
		expect(isRootAgentThread("Chat", "C2")).toBe(false);
	});
});

describe("last agent", () => {
	it("remembers the last agent in storage", () => {
		rememberAgent("UA-3");
		expect(lastAgent()).toBe("UA-3");
	});
});

describe("openAgentThread", () => {
	it("seeds the state and pushes the thread", () => {
		const router = { push: vi.fn(), replace: vi.fn() };
		openAgentThread(router, { conversation: "C5", agent: "UA-1", agent_name: "A" });
		expect(router.push).toHaveBeenCalledWith("/c/C5");
		expect(isAgentThreadOn("C5")).toBe(true);
	});

	it("replaces the route when asked, and ignores an answer without a conversation", () => {
		const router = { push: vi.fn(), replace: vi.fn() };
		openAgentThread(router, { conversation: "C5", agent: "UA-1" }, { replace: true });
		expect(router.replace).toHaveBeenCalledWith("/c/C5");
		openAgentThread(router, {});
		expect(router.push).not.toHaveBeenCalled();
	});
});

describe("briefJob", () => {
	it("is the first sentence of the brief", async () => {
		const { briefJob } = await import("./agentThread");
		expect(briefJob("Chase overdue invoices. Then report to me.")).toBe(
			"Chase overdue invoices."
		);
		expect(briefJob("  Answer\n questions about stock?  Yes. ")).toBe(
			"Answer questions about stock?"
		);
		expect(briefJob("")).toBe("");
		expect(briefJob(null)).toBe("");
	});

	it("takes a brief with no full stop whole, and cuts a long one at 140 characters", async () => {
		const { briefJob } = await import("./agentThread");
		expect(briefJob("Watch stock levels")).toBe("Watch stock levels");
		const long = "a".repeat(300);
		const out = briefJob(long);
		expect(out.length).toBe(140);
		expect(out.endsWith("…")).toBe(true);
	});

	it("clears the avatar and the job with the rest of the state", () => {
		agentThread.avatar = { shape: "circle", color: "#2563eb" };
		agentThread.job = "x";
		clearAgentThread();
		expect(agentThread.avatar).toBeNull();
		expect(agentThread.job).toBe("");
	});
});

describe("agentJobLine", () => {
	it("uses a job field when the agent has one", async () => {
		const { agentJobLine } = await import("./agentThread");
		expect(
			agentJobLine({ job: "Chase overdue invoices.", instructions: "You are Bot." })
		).toBe("Chase overdue invoices.");
	});

	it("shows a brief written under headings as one plain sentence, no markdown", async () => {
		const { agentJobLine } = await import("./agentThread");
		const brief =
			"## Job\nHelp with this daily ERP work, step by step.\n- Purchase Invoice: Submit\n\n## Never\n- Never pay.";
		expect(agentJobLine({ instructions: brief })).toBe(
			"Help with this daily ERP work, step by step."
		);
	});

	it("takes the person's own words from a wizard-made brief, not the boilerplate", async () => {
		const { agentJobLine } = await import("./agentThread");
		const brief =
			"You are Stock bot. Help the person who uses you with their work in Jarvis. Use only your tools.\n\n" +
			"Your job, in the words of the person who made you:\nWatch stock and tell me early. Then more.\n\nRules:\n- Ask first.";
		expect(agentJobLine({ instructions: brief })).toBe("Watch stock and tell me early.");
	});

	it("skips leading 'You are' sentences and takes the next one", async () => {
		const { agentJobLine } = await import("./agentThread");
		expect(
			agentJobLine({
				instructions: "You are Sam. You are calm. Chase late payers. Be brief.",
			})
		).toBe("Chase late payers.");
	});

	it("omits the line when only the boilerplate is left", async () => {
		const { agentJobLine } = await import("./agentThread");
		const stock =
			"You are Sam. Help the person who uses you with their work in Jarvis. Use only your tools.";
		expect(agentJobLine({ instructions: stock })).toBe("");
		expect(agentJobLine({ instructions: "You are Sam." })).toBe("");
		expect(agentJobLine({})).toBe("");
	});

	it("keeps the line to 140 characters", async () => {
		const { agentJobLine } = await import("./agentThread");
		expect(agentJobLine({ instructions: "Do " + "x".repeat(300) }).length).toBeLessThanOrEqual(
			140
		);
	});
});
