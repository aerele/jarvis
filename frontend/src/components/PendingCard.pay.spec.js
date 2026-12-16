import { describe, it, expect, vi, beforeEach } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";

const api = vi.hoisted(() => ({ confirmPay: vi.fn() }));
vi.mock("@/api/agentsFramework", () => api);
vi.mock(
	"frappe-ui",
	async () => (await import("@/pages/agents/components/frappeUiStubs.js")).stubs,
);

import { pendingCardOf } from "@/lib/actionSummary";
import PendingCard from "./PendingCard.vue";

const CARD = {
	kind: "pay_approval",
	headline: "Approve payment",
	button: "Place your order",
	agent_says: "2 items from amazon.in, ₹2,499.00",
	page_title_untrusted: "<b>Checkout</b>",
	host: "www.amazon.in",
	origin: "https://www.amazon.in",
	agent: "UA-1",
	conversation: "CONV-1",
};
const TOKEN = "TOKEN-1";

beforeEach(() => {
	api.confirmPay.mockReset();
});

describe("the Approve payment card", () => {
	it("passes the card gate and shows what, amount and site", () => {
		expect(pendingCardOf({ preview: { card: CARD } })).toBeTruthy();
		const w = mount(PendingCard, { props: { card: CARD, itemId: TOKEN } });
		expect(w.find("[data-pay-head]").text()).toBe("Approve payment");
		expect(w.find("[data-pay-host]").text()).toContain("www.amazon.in");
		expect(w.find("[data-pay-button]").text()).toContain("Place your order");
		expect(w.find("[data-pay-says]").text()).toBe(
			"The agent says: 2 items from amazon.in, ₹2,499.00",
		);
		expect(w.find("[data-pay-title]").text()).toBe("Page title: <b>Checkout</b>");
		expect(w.find("[data-pay-warning]").exists()).toBe(false);
	});

	it("warns when the button does not look like a payment button", () => {
		const w = mount(PendingCard, {
			props: {
				card: {
					...CARD,
					button: "Add to cart",
					warning: "This button does not look like a payment button.",
				},
				itemId: TOKEN,
			},
		});
		expect(w.find("[data-pay-warning]").text()).toBe(
			"This button does not look like a payment button.",
		);
	});

	it("Pay answers only this card, once the person presses it", async () => {
		api.confirmPay.mockResolvedValue({ continued: true });
		const w = mount(PendingCard, { props: { card: CARD, itemId: TOKEN } });
		expect(api.confirmPay).not.toHaveBeenCalled();
		await w.find("[data-pay-yes]").trigger("click");
		await flushPromises();
		expect(api.confirmPay).toHaveBeenCalledWith({ card: TOKEN, conversation: "CONV-1" });
		expect(w.text()).toContain("Paying.");
	});

	it("shows the server's sentence when the payment is refused", async () => {
		api.confirmPay.mockRejectedValue({
			messages: ["This payment request is no longer open."],
		});
		const w = mount(PendingCard, { props: { card: CARD, itemId: TOKEN } });
		await w.find("[data-pay-yes]").trigger("click");
		await flushPromises();
		expect(w.text()).toContain("This payment request is no longer open.");
		expect(w.text()).not.toContain("Paying.");
	});

	it("Not now asks the thread to drop the card", async () => {
		const onDismiss = vi.fn();
		const w = mount(PendingCard, { props: { card: CARD, itemId: TOKEN, onDismiss } });
		await w.find("[data-pay-no]").trigger("click");
		expect(onDismiss).toHaveBeenCalled();
		expect(api.confirmPay).not.toHaveBeenCalled();
	});
});
