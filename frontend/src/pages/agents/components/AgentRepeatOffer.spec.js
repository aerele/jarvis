import { describe, it, expect, vi, beforeEach } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";

const api = vi.hoisted(() => ({
	getRepeatOffer: vi.fn(),
	startRepeatOffer: vi.fn(),
	declineRepeatOffer: vi.fn(),
}));
vi.mock("@/api/agentsFramework", () => api);
vi.mock("frappe-ui", async () => (await import("./frappeUiStubs.js")).stubs);
import AgentRepeatOffer from "./AgentRepeatOffer.vue";
import { firstRoutineShown } from "@/lib/routineOffer";

const LEAD =
	"You asked me this 3 times in 2 weeks. I can do it on my own and bring you the result.";

function make(props = {}) {
	return mount(AgentRepeatOffer, {
		props: { agent: { name: "ag1", is_owner: true }, ...props },
	});
}

beforeEach(() => {
	Object.values(api).forEach((f) => f.mockReset());
	api.getRepeatOffer.mockResolvedValue({ offer: true });
	api.startRepeatOffer.mockResolvedValue({ offer: false, message: "Set up the routine" });
	api.declineRepeatOffer.mockResolvedValue({ offer: false });
	firstRoutineShown.value = false;
});

describe("AgentRepeatOffer", () => {
	it("shows the lead line and both buttons only when the server has an offer", async () => {
		const w = make();
		await flushPromises();
		expect(w.find("[data-lead]").text()).toBe(LEAD);
		expect(w.find("[data-set-up]").text()).toBe("Set it up");
		expect(w.find("[data-not-now]").text()).toBe("Not now");
		api.getRepeatOffer.mockResolvedValue({ offer: false });
		const none = make();
		await flushPromises();
		expect(none.find("[data-repeat-offer]").exists()).toBe(false);
	});

	it("Set it up sends the server's message and hides the card", async () => {
		const w = make();
		await flushPromises();
		await w.find("[data-set-up]").trigger("click");
		await flushPromises();
		expect(api.startRepeatOffer).toHaveBeenCalledWith("ag1");
		expect(w.emitted("send")).toEqual([["Set up the routine"]]);
		expect(w.find("[data-repeat-offer]").exists()).toBe(false);
	});

	it("Not now calls the decline and hides the card", async () => {
		const w = make();
		await flushPromises();
		await w.find("[data-not-now]").trigger("click");
		await flushPromises();
		expect(api.declineRepeatOffer).toHaveBeenCalledWith("ag1");
		expect(w.emitted("send")).toBeUndefined();
		expect(w.find("[data-repeat-offer]").exists()).toBe(false);
	});

	it("waits while the first-routine card or a routine proposal card is shown", async () => {
		firstRoutineShown.value = true;
		const w = make();
		await flushPromises();
		expect(w.find("[data-repeat-offer]").exists()).toBe(false);
		firstRoutineShown.value = false;
		await flushPromises();
		expect(w.find("[data-repeat-offer]").exists()).toBe(true);
		await w.setProps({ proposalWaits: true });
		expect(w.find("[data-repeat-offer]").exists()).toBe(false);
	});
});
