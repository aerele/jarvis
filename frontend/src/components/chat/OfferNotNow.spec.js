import { describe, it, expect, vi, beforeEach } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";

const api = vi.hoisted(() => ({ offerNotNow: vi.fn() }));
vi.mock("@/api/userAgents", () => api);
const toasts = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn() }));
vi.mock("frappe-ui", async () => ({
	...(await import("@/pages/agents/components/frappeUiStubs.js")).stubs,
	toast: toasts,
}));

import OfferNotNow from "./OfferNotNow.vue";

const mountIt = (props = {}) =>
	mount(OfferNotNow, { props: { agent: "UA-1", offer: { feature: "telegram" }, ...props } });

beforeEach(() => {
	vi.clearAllMocks();
});

describe("OfferNotNow", () => {
	it("shows nothing for a reply without an offer", () => {
		expect(mountIt({ offer: null }).find("[data-offer-not-now]").exists()).toBe(false);
		expect(mountIt({ offer: {} }).find("[data-offer-not-now]").exists()).toBe(false);
	});

	it("shows nothing when the agent is not known", () => {
		expect(mountIt({ agent: "" }).find("[data-offer-not-now]").exists()).toBe(false);
	});

	it("tells the server and then hides itself", async () => {
		api.offerNotNow.mockResolvedValue({ ok: true });
		const w = mountIt();
		await w.find("[data-offer-not-now-button]").trigger("click");
		await flushPromises();
		expect(api.offerNotNow).toHaveBeenCalledWith("UA-1", "telegram", undefined);
		expect(w.find("[data-offer-not-now]").exists()).toBe(false);
	});

	it("passes the routine of a stack offer", async () => {
		api.offerNotNow.mockResolvedValue({ ok: true });
		const w = mountIt({ offer: { feature: "stack", routine: "R-1" } });
		await w.find("[data-offer-not-now-button]").trigger("click");
		await flushPromises();
		expect(api.offerNotNow).toHaveBeenCalledWith("UA-1", "stack", "R-1");
	});

	it("keeps the button and says so when the call fails", async () => {
		api.offerNotNow.mockRejectedValue(new Error("down"));
		const w = mountIt();
		await w.find("[data-offer-not-now-button]").trigger("click");
		await flushPromises();
		expect(toasts.error).toHaveBeenCalled();
		expect(w.find("[data-offer-not-now-button]").exists()).toBe(true);
	});
});
