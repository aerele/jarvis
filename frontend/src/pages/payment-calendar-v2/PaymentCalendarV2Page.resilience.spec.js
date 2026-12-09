import { flushPromises, mount } from "@vue/test-utils";
import { createMemoryHistory, createRouter } from "vue-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import * as api from "@/api/paymentCalendarV2";
import { expandFixture } from "@/api/paymentCalendarV2Stub";
import { report } from "@/lib/errorReporter";
import PaymentCalendarV2Page from "./PaymentCalendarV2Page.vue";

vi.mock("@/lib/errorReporter", () => ({ report: vi.fn() }));
vi.mock("frappe-ui", () => ({
	call: vi.fn(),
	Autocomplete: { template: "<div />" },
	Breadcrumbs: { template: "<nav />" },
	FeatherIcon: { template: "<i />" },
}));
vi.mock("@/components/LayoutHeader.vue", () => ({
	default: { template: '<header><slot name="left-header" /></header>' },
}));
vi.mock("@/api/paymentCalendarV2", async (load) => ({
	...(await load()),
	listCompanies: vi.fn(),
	getContext: vi.fn(),
	getPreferences: vi.fn(),
	setPreferences: vi.fn(),
	getOverview: vi.fn(),
	getCalendar: vi.fn(),
}));
// The first load of the list dialog fails, as a lost network does for a chunk. The next one works.
const chunk = vi.hoisted(() => ({ fail: false }));
vi.mock("@/components/payment-calendar-v2/ListDialog.vue", () => {
	if (chunk.fail) {
		chunk.fail = false;
		throw new Error("Failed to fetch dynamically imported module");
	}
	return {
		default: {
			name: "ListDialog",
			props: ["request", "context"],
			emits: ["close"],
			template: '<div class="list-dialog-stub" role="dialog">{{ request.kind }}</div>',
		},
	};
});

const network = { ok: false, code: "network_error", state: "failed", retryable: true };
let wrapper;

beforeEach(() => {
	vi.resetAllMocks();
	vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout", "Date"] });
	vi.spyOn(document, "hidden", "get").mockReturnValue(false);
	api.listCompanies.mockResolvedValue(expandFixture("F01"));
	api.getPreferences.mockResolvedValue(expandFixture("F06"));
	api.getContext.mockResolvedValue(expandFixture("F02"));
	api.getOverview.mockResolvedValue(expandFixture("F10"));
	api.getCalendar.mockResolvedValue(expandFixture("F30"));
	api.setPreferences.mockResolvedValue(expandFixture("F08"));
});
afterEach(() => {
	wrapper?.unmount();
	vi.useRealTimers();
	vi.restoreAllMocks();
});

async function mountPage() {
	const router = createRouter({
		history: createMemoryHistory(),
		routes: [{ path: "/", component: PaymentCalendarV2Page }],
	});
	await router.push("/");
	wrapper = mount(PaymentCalendarV2Page, {
		attachTo: document.body,
		global: { plugins: [router] },
	});
	await vi.advanceTimersByTimeAsync(0);
	await flushPromises();
}
const button = (label) => wrapper.findAll("button").find((item) => item.text() === label);

describe("Payment Calendar v2 page: a refresh that fails", () => {
	it("keeps the figures and shows a line with the old stamp and Retry, not the error panel", async () => {
		api.getOverview.mockResolvedValueOnce(expandFixture("F14"));
		await mountPage();
		api.getOverview.mockResolvedValue(network);
		await vi.advanceTimersByTimeAsync(15000);
		expect(wrapper.find('[role="alert"]').exists()).toBe(false);
		expect(wrapper.find("strong.pcal2-headline-value").exists()).toBe(true);
		expect(wrapper.text()).toContain("Could not refresh. Showing data as of 12:41.");
		api.getOverview.mockResolvedValue(expandFixture("F10"));
		await wrapper
			.findAll("button")
			.filter((item) => item.text() === "Retry")[0]
			.trigger("click");
		await flushPromises();
		expect(wrapper.text()).not.toContain("Could not refresh");
	});

	it("shows the error panel when the very first read fails", async () => {
		api.getOverview.mockResolvedValue(network);
		await mountPage();
		expect(wrapper.get('[role="alert"]').attributes("data-error-code")).toBe("network_error");
		expect(wrapper.text()).not.toContain("Could not refresh");
	});
});

describe("Payment Calendar v2 page: the Refresh button", () => {
	it("says in a status line when the refresh finished", async () => {
		await mountPage();
		await button("Refresh").trigger("click");
		await vi.advanceTimersByTimeAsync(0);
		await flushPromises();
		const notice = document.querySelector(".pcal-v2-list-notice");
		expect(notice.getAttribute("role")).toBe("status");
		expect(notice.textContent).toBe("Updated: as of 13:08");
		await vi.advanceTimersByTimeAsync(4000);
		expect(document.querySelector(".pcal-v2-list-notice")).toBeNull();
	});

	it("says nothing while the answer is still refreshing, then once with the new stamp", async () => {
		await mountPage();
		api.getOverview.mockResolvedValueOnce(expandFixture("F14"));
		await button("Refresh").trigger("click");
		await vi.advanceTimersByTimeAsync(0);
		await flushPromises();
		expect(wrapper.text()).toContain("Last Updated: 12:41· updating…");
		expect(document.querySelector(".pcal-v2-list-notice")).toBeNull();
		api.getOverview.mockResolvedValue(expandFixture("F10"));
		const seen = [];
		for (let second = 0; second < 70; second++) {
			await vi.advanceTimersByTimeAsync(1000);
			const text = document.querySelector(".pcal-v2-list-notice")?.textContent;
			if (text && seen.at(-1) !== text) seen.push(text);
		}
		expect(seen).toEqual(["Updated: as of 13:08"]);
	});

	it("shows no Updated notice when the refresh fails, only the could-not-refresh line", async () => {
		await mountPage();
		api.getOverview.mockResolvedValue(network);
		await button("Refresh").trigger("click");
		for (let second = 0; second < 70; second++) {
			await vi.advanceTimersByTimeAsync(1000);
			expect(document.body.textContent).not.toContain("Updated: as of");
		}
		await flushPromises();
		expect(wrapper.text()).toContain("Could not refresh. Showing data as of 13:08.");
	});
});

describe("Payment Calendar v2 page: the invoice list chunk", () => {
	it("shows a notice and reports a chunk that fails to load, then loads it on the next click", async () => {
		chunk.fail = true;
		vi.resetModules();
		await mountPage();
		const open = () => wrapper.get('button[aria-label="View Payable adjustments"]');
		await open().trigger("click");
		await vi.advanceTimersByTimeAsync(0);
		await flushPromises();
		expect(report).toHaveBeenCalledWith(
			expect.objectContaining({
				error_code: "chunk_load",
				error_class: "PaymentCalendarListChunk",
			})
		);
		expect(document.querySelector(".pcal-v2-list-notice").textContent).toBe(
			"Invoice list is unavailable. Try again."
		);
		expect(wrapper.find(".list-dialog-stub").exists()).toBe(false);
		await open().trigger("click");
		await vi.advanceTimersByTimeAsync(0);
		await flushPromises();
		expect(wrapper.find(".list-dialog-stub").exists()).toBe(true);
	});
});
