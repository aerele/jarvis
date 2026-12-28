// The card under a failed reply renders the classifier's `card` and nothing raw.
import { describe, expect, test, vi } from "vitest";
import { mount } from "@vue/test-utils";

vi.mock("frappe-ui", () => ({
	Badge: { props: ["label"], template: "<span>{{ label }}</span>" },
	Button: {
		props: ["variant", "disabled"],
		template: '<button :data-variant="variant" :disabled="disabled"><slot /></button>',
	},
	FeatherIcon: { template: "<i />" },
}));

import TurnErrorCard from "./TurnErrorCard.vue";

const card = {
	title: "Your ChatGPT plan limit is used up",
	reason: "The Plus plan allows no more messages until 3:01 PM.",
	steps: ["Wait until 3:01 PM.", "Then send the message again."],
	passOn: "",
	side: { key: "provider", label: "ChatGPT side · not Jarvis" },
	tone: "wait",
	quote: "",
	models: ["gpt-5.6-terra"],
};

describe("TurnErrorCard", () => {
	test("renders title, reason, the steps on one line and whose side", () => {
		const w = mount(TurnErrorCard, { props: { card } });
		const text = w.text();
		expect(text).toContain(card.title);
		expect(text).toContain(card.reason);
		expect(w.find(".jv-errcard-steps").text()).toBe(
			"Wait until 3:01 PM. Then send the message again."
		);
		expect(text).toContain(card.side.label);
	});

	test.each([
		[{ canReconnect: true, canAddModel: true }, "reconnect"],
		[{ canAddModel: true }, "add-model"],
		[{}, "retry"],
	])("with %o the solid button is %s", async (offered, main) => {
		const w = mount(TurnErrorCard, {
			props: { card, canRetry: true, retryLabel: "Retry", ...offered },
		});
		const solid = w.findAll('button[data-variant="solid"]');
		expect(solid).toHaveLength(1);
		expect(solid[0].attributes("data-action")).toBe(main);
		expect(w.find("button").attributes("data-action")).toBe(main);
		await solid[0].trigger("click");
		expect(Object.keys(w.emitted()).filter((e) => e !== "click")).toEqual([main]);
	});

	test("never prints the raw error or per-model rows it is handed", () => {
		const quote = "429: usage_limit_reached for this account.";
		const w = mount(TurnErrorCard, {
			props: { card: { ...card, quote, models: ["gpt-5.6-sol", "gpt-5.6-terra"] } },
		});
		expect(w.text()).not.toContain(quote);
	});

	test("the reference line shows only on a Jarvis side card, where support needs it", () => {
		const props = { card, runRef: "p14onvale7" };
		expect(mount(TurnErrorCard, { props }).find(".jv-errcard-foot").exists()).toBe(false);
		const ours = { ...card, side: { key: "jarvis", label: "Jarvis side" } };
		const foot = mount(TurnErrorCard, { props: { ...props, card: ours } }).find(
			".jv-errcard-foot"
		);
		expect(foot.text()).toBe("Ref p14onvale7 · gpt-5.6-terra");
	});

	test("with the backup model button, steps the card already says are not repeated", () => {
		const limit = {
			...card,
			reason: "Your ChatGPT Plus plan is used up until 7:40 AM.",
			steps: ["Try again after 7:40 AM.", "Add a backup model to avoid this."],
		};
		const shown = (c, offered) =>
			mount(TurnErrorCard, { props: { card: c, ...offered } }).find(".jv-errcard-steps");
		expect(shown(limit, { canAddModel: true }).exists()).toBe(false);
		expect(shown(limit, {}).text()).toBe(limit.steps.join(" "));
		const noTime = {
			...limit,
			reason: "Your ChatGPT limit is reached.",
			steps: [
				"Check the reset time in your ChatGPT account.",
				"Add a backup model to avoid this.",
			],
		};
		expect(shown(noTime, { canAddModel: true }).text()).toBe(noTime.steps[0]);
	});

	test("shows the admin message box only when there is a message to pass on", () => {
		expect(mount(TurnErrorCard, { props: { card } }).text()).not.toContain(
			"Message for your admin"
		);
		const passOn = "Please check the ChatGPT plan.";
		const text = mount(TurnErrorCard, { props: { card: { ...card, passOn } } }).text();
		expect(text).toContain("Message for your admin");
		expect(text).toContain(passOn);
	});
});
