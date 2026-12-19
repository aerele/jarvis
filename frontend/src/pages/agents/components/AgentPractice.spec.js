import { describe, it, expect, vi, beforeEach } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";

const api = vi.hoisted(() => ({
	practice: vi.fn(),
	practiceStart: vi.fn(),
	practiceMark: vi.fn(),
	practiceTurnOff: vi.fn(),
	connectApp: vi.fn(),
}));
vi.mock("@/api/agentPractice", () => api);
vi.mock("@/components/settings/oauthSignin", () => ({ signIn: vi.fn() }));
vi.mock("./AgentSetupDialog.vue", () => ({ default: { template: "<i />" } }));
vi.mock("frappe-ui", async () => (await import("./frappeUiStubs.js")).stubs);

import AgentPractice from "./AgentPractice.vue";
import { needsPractice } from "@/lib/agentPractice";

const agent = { name: "UA-1", agent_name: "Helper", draft: 1 };
const wrongReport = {
	status: "done",
	chat_open: false,
	routines: [
		{
			routine: "R1",
			title: "Draft bills",
			when_words: "Weekdays",
			enabled: 1,
			verdict: "wrong",
			steps: [{ label: "Took the old rate", state: "wrong" }],
		},
	],
};
const mountIt = () => mount(AgentPractice, { props: { agent } });

beforeEach(() => vi.clearAllMocks());

describe("practice page", () => {
	it("says the wait is usually under a minute, not 2 minutes", async () => {
		api.practice.mockResolvedValue({ status: "none", routines: [] });
		const w = mountIt();
		await flushPromises();
		expect(w.text()).toContain("Usually under a minute");
		expect(w.text()).not.toContain("2 minutes");
	});

	it("locks the chat while practice is needed and says so", async () => {
		api.practice.mockResolvedValue(wrongReport);
		const w = mountIt();
		await flushPromises();
		expect(w.find("[data-locked-composer]").exists()).toBe(true);
		expect(needsPractice({ draft: 1, needs_practice: 1, practice_passed: 0 })).toBe(true);
		expect(needsPractice({ draft: 1, needs_practice: 1, practice_passed: 1 })).toBe(false);
	});

	it("tells the frame when the report opens the chat", async () => {
		api.practice.mockResolvedValue({ ...wrongReport, chat_open: false });
		const w = mountIt();
		await flushPromises();
		api.practiceMark.mockResolvedValue({ ...wrongReport, chat_open: true });
		await w.find("[data-mark-right]").trigger("click");
		await flushPromises();
		expect(w.emitted("chat-open")).toBeTruthy();
	});

	it("Wrong shows Turn off, and it turns that routine off", async () => {
		api.practice.mockResolvedValue(wrongReport);
		api.practiceTurnOff.mockResolvedValue({
			...wrongReport,
			routines: [{ ...wrongReport.routines[0], enabled: 0 }],
		});
		const w = mountIt();
		await flushPromises();
		await w.find("[data-turn-off]").trigger("click");
		await flushPromises();
		expect(api.practiceTurnOff).toHaveBeenCalledWith("UA-1", "R1");
		expect(w.find("[data-routine-card]").exists()).toBe(false);
	});

	it("opens the chat when no routine is on (chat-only helper)", async () => {
		api.practice.mockResolvedValue({
			status: "done",
			chat_open: true,
			routines: [{ routine: "R1", title: "Draft bills", enabled: 0 }],
		});
		const w = mountIt();
		await flushPromises();
		expect(w.emitted("chat-open")).toBeTruthy();
		expect(w.find("[data-banner-text]").text()).toContain("chat is open");
		expect(w.find("[data-locked-composer]").text()).toContain("The chat is open");
	});
});

describe("practice errors", () => {
	it("says a failed load in plain words, never the raw refusal", async () => {
		api.practice.mockRejectedValue({ message: "Not permitted", exc_type: "PermissionError" });
		const w = mountIt();
		await flushPromises();
		expect(w.text()).not.toContain("Not permitted");
		expect(w.find("[data-practice-card]").text()).toContain("could not be loaded");
		w.unmount();
	});

	it("shows a stopped write step with its note", async () => {
		api.practice.mockResolvedValue({
			status: "done",
			routines: [
				{
					routine: "R2",
					title: "Send reminders",
					when_words: "Weekdays",
					enabled: 1,
					verdict: "",
					steps: [
						{
							label: "Email each reminder",
							state: "stopped",
							note: "stopped before send",
						},
					],
				},
			],
		});
		const w = mountIt();
		await flushPromises();
		expect(w.find("[data-step-note]").text()).toBe("stopped before send");
	});
});

describe("practice card counts only the routines that are on", () => {
	it("says 2 routines, lists those, and names the one left out in a grey line", async () => {
		api.practice.mockResolvedValue({
			status: "none",
			routines_on: 2,
			made_with: {
				routines: [
					{
						routine: "A",
						title: "Routine A",
						when_words: "Weekdays at 9:30",
						enabled: true,
					},
					{
						routine: "B",
						title: "Routine B",
						when_words: "Weekdays at 9:30",
						enabled: true,
					},
				],
				left_out: ["Routine C"],
				apps: [],
			},
		});
		const w = mountIt();
		await flushPromises();
		expect(w.find("[data-practice-card]").text()).toContain("its 2 routines");
		expect(w.find("[data-made-with]").text()).not.toContain("Routine C Weekdays");
		expect(w.find("[data-left-out]").text()).toBe("Not in this practice: Routine C");
	});
});
