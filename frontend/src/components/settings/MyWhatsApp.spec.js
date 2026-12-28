import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { KeepAlive, h, ref } from "vue";
import { mount, flushPromises } from "@vue/test-utils";

/** How a user proves that the linked phone is theirs. */

const api = vi.hoisted(() => ({ whatsappMyNumbers: vi.fn(), whatsappCreateCode: vi.fn() }));
vi.mock("@/api", () => api);
vi.mock("frappe-ui", () => ({
	Badge: { props: ["label"], template: "<b>{{ label }}</b>" },
	Button: {
		props: ["label", "tooltip", "disabled", "link"],
		emits: ["click"],
		template: `<button :data-label="label || tooltip" :data-link="link" :disabled="disabled" @click="$emit('click')" />`,
	},
	toast: { success: vi.fn(), error: vi.fn() },
}));

import { toast } from "frappe-ui";
import MyWhatsApp from "@/components/settings/MyWhatsApp.vue";

const info = (state, over = {}) => ({
	business_number: "+91 80000 00000",
	assistant_name: "Priya",
	numbers: [{ number: "919999900001", state }],
	...over,
});
const button = (w, label) => w.find(`button[data-label="${label}"]`);
let wrapper;
async function open(reply) {
	api.whatsappMyNumbers.mockResolvedValue(reply);
	wrapper = mount(MyWhatsApp);
	await flushPromises();
	return wrapper;
}

describe("MyWhatsApp", () => {
	beforeEach(() => {
		vi.useFakeTimers();
		Object.values(api).forEach((fn) => fn.mockReset());
		toast.success.mockReset();
		toast.error.mockReset();
	});
	afterEach(() => {
		wrapper?.unmount();
		vi.useRealTimers();
	});

	it("shows nothing while loading, and nothing to a user without a number", async () => {
		api.whatsappMyNumbers.mockResolvedValue(info("none", { numbers: [] }));
		wrapper = mount(MyWhatsApp);
		expect(wrapper.text()).toBe("");
		await flushPromises();
		expect(wrapper.text()).toBe("");
	});

	it("offers Retry when the check fails", async () => {
		api.whatsappMyNumbers
			.mockRejectedValueOnce(new Error("x"))
			.mockResolvedValue(info("none"));
		wrapper = mount(MyWhatsApp);
		await flushPromises();
		expect(wrapper.text()).toContain("Could not check your WhatsApp number.");
		await button(wrapper, "Retry").trigger("click");
		await flushPromises();
		expect(wrapper.text()).toContain("+919999900001");
	});

	it("says it is an AI and which number the messages come from", async () => {
		await open(info("none"));
		expect(wrapper.text()).toContain("Priya is an AI, not a person.");
		expect(wrapper.text()).toContain("answers from +91 80000 00000");
		expect(wrapper.text()).toContain("waits for your approval");
		expect(wrapper.text()).toContain("are stored in Jarvis");
	});

	it.each([
		["none", "Get a code and send it", "Get code"],
		["pending", "You have a code that still works", "Get a new code"],
		["expired", "Your code has expired", "Get a new code"],
		["locked", "Too many wrong codes", "Get a new code"],
	])("explains %s and offers a code", async (state, text, label) => {
		await open(info(state));
		expect(wrapper.text()).toContain(text);
		expect(button(wrapper, label).attributes("disabled")).toBeUndefined();
	});

	it("offers no code before the company has connected a number", async () => {
		await open(info("none", { business_number: "" }));
		expect(wrapper.text()).toContain("has not connected its WhatsApp number yet");
		expect(button(wrapper, "Get code").attributes("disabled")).toBeDefined();
	});

	it("shows the code, then the verified state once the message arrives", async () => {
		await open(info("none"));
		api.whatsappCreateCode.mockResolvedValue({ code: "012345", valid_minutes: 15 });
		api.whatsappMyNumbers.mockResolvedValue(info("pending"));
		await button(wrapper, "Get code").trigger("click");
		await flushPromises();
		expect(wrapper.find("[data-code]").text()).toBe("012345");
		expect(wrapper.text()).toContain("within 15 minutes");
		expect(wrapper.text()).toContain("you agree to get WhatsApp messages");
		expect(button(wrapper, "Open WhatsApp").attributes("data-link")).toBe(
			"https://wa.me/918000000000?text=012345"
		);
		await vi.advanceTimersByTimeAsync(5000);
		expect(wrapper.find("[data-code]").exists()).toBe(true);
		api.whatsappMyNumbers.mockResolvedValue(info("verified"));
		await vi.advanceTimersByTimeAsync(5000);
		expect(wrapper.find("[data-code]").exists()).toBe(false);
		expect(wrapper.text()).toContain("Verified");
		expect(wrapper.text()).toContain("For 10 minutes after that");
		expect(toast.success).toHaveBeenCalled();
		const calls = api.whatsappMyNumbers.mock.calls.length;
		await vi.advanceTimersByTimeAsync(20000);
		expect(api.whatsappMyNumbers.mock.calls.length).toBe(calls);
	});

	it("takes an expired code off the screen", async () => {
		await open(info("none"));
		api.whatsappCreateCode.mockResolvedValue({ code: "012345", valid_minutes: 15 });
		await button(wrapper, "Get code").trigger("click");
		await flushPromises();
		api.whatsappMyNumbers.mockResolvedValue(info("expired"));
		await vi.advanceTimersByTimeAsync(5000);
		expect(wrapper.find("[data-code]").exists()).toBe(false);
		expect(wrapper.text()).toContain("Your code has expired");
	});

	it("says when it cannot check, and stops at the end of the code", async () => {
		await open(info("none"));
		api.whatsappCreateCode.mockResolvedValue({ code: "012345", valid_minutes: 1 });
		await button(wrapper, "Get code").trigger("click");
		await flushPromises();
		api.whatsappMyNumbers.mockRejectedValue(new Error("down"));
		await vi.advanceTimersByTimeAsync(5000);
		expect(wrapper.text()).toContain("Could not check for your message.");
		await vi.advanceTimersByTimeAsync(60000);
		expect(wrapper.find("[data-code]").exists()).toBe(false);
		expect(wrapper.text()).toContain("Your code has expired");
		const calls = api.whatsappMyNumbers.mock.calls.length;
		await vi.advanceTimersByTimeAsync(60000);
		expect(api.whatsappMyNumbers.mock.calls.length).toBe(calls);
	});

	it("tells a verified user when the business number is gone", async () => {
		await open(info("verified", { business_number: "" }));
		expect(wrapper.text()).toContain("has not connected its WhatsApp number yet");
		expect(wrapper.text()).not.toContain("Write to");
	});

	it("checks again each time the pane is shown, but only once at first", async () => {
		api.whatsappMyNumbers.mockResolvedValue(info("none"));
		const show = ref(true);
		wrapper = mount({
			render: () => h(KeepAlive, null, () => (show.value ? h(MyWhatsApp) : null)),
		});
		await flushPromises();
		expect(api.whatsappMyNumbers).toHaveBeenCalledTimes(1);
		show.value = false;
		await flushPromises();
		show.value = true;
		await flushPromises();
		expect(api.whatsappMyNumbers).toHaveBeenCalledTimes(2);
	});

	it("stops asking when the pane closes", async () => {
		await open(info("none"));
		api.whatsappCreateCode.mockResolvedValue({ code: "012345", valid_minutes: 15 });
		await button(wrapper, "Get code").trigger("click");
		await flushPromises();
		// Closed while a question is still out: its answer must not start the next one.
		let answer;
		api.whatsappMyNumbers.mockReturnValue(new Promise((resolve) => (answer = resolve)));
		await vi.advanceTimersByTimeAsync(5000);
		const calls = api.whatsappMyNumbers.mock.calls.length;
		wrapper.unmount();
		answer(info("pending"));
		await vi.advanceTimersByTimeAsync(20000);
		expect(api.whatsappMyNumbers.mock.calls.length).toBe(calls);
	});
});
