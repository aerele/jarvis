import { flushPromises, mount } from "@vue/test-utils";
import { nextTick } from "vue";
import { createMemoryHistory, createRouter } from "vue-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { expandFixture } from "@/api/paymentCalendarV2Stub";
import { report } from "@/lib/errorReporter";
import PaymentCalendarV2Page from "./PaymentCalendarV2Page.vue";

vi.mock("@/lib/errorReporter", () => ({ report: vi.fn() }));
vi.mock("frappe-ui", () => ({
	call: vi.fn(),
	Breadcrumbs: { template: "<nav />" },
	FeatherIcon: { template: "<i />" },
}));
vi.mock("@/components/LayoutHeader.vue", () => ({
	default: { template: '<header><slot name="left-header" /></header>' },
}));
// The list dialog belongs to another lane: the page only has to mount it and listen for `close`.
vi.mock("@/components/payment-calendar-v2/ListDialog.vue", () => ({
	__esModule: true,
	default: {
		name: "ListDialog",
		props: ["request", "formats", "context"],
		emits: ["close", "refused"],
		template:
			'<div class="list-dialog-stub" role="dialog" tabindex="-1" @keydown.esc="$emit(\'close\')">{{ request.kind }} {{ request.side }}</div>',
	},
}));

let wrapper;
beforeEach(() => vi.stubEnv("VITE_PCAL_V2_STUB", "1"));
afterEach(() => {
	wrapper?.unmount();
	window.history.replaceState({}, "", "/");
	vi.unstubAllEnvs();
	vi.unstubAllGlobals();
});

async function render(query = "", fixture = "", historyState = {}) {
	window.history.replaceState(historyState, "", fixture ? "/?pcal_stub=" + fixture : "/");
	const router = createRouter({
		history: createMemoryHistory(),
		routes: [
			{ path: "/", component: PaymentCalendarV2Page },
			{ path: "/c/:id", name: "Conversation", component: { template: "<div />" } },
		],
	});
	if (historyState.back) await router.push(historyState.back);
	await router.push("/" + query);
	wrapper = mount(PaymentCalendarV2Page, {
		attachTo: document.body,
		global: { plugins: [router] },
	});
	await vi.waitFor(() => {
		const loaded =
			wrapper.find(".pcal2-headline-value").exists() ||
			wrapper.find("progress").exists() ||
			wrapper.find('[role="alert"]').exists();
		expect(loaded).toBe(true);
	});
	await flushPromises();
	return router;
}

function control(label) {
	return wrapper.findAll("button").find((button) => button.text() === label);
}

describe("Payment Calendar v2 page", () => {
	it("shows the ledger refusal on entry without figures, Retry or an error report", async () => {
		report.mockClear();
		vi.stubEnv("VITE_PCAL_V2_STUB", "0");
		vi.stubGlobal(
			"fetch",
			vi.fn(async (url) => {
				const method = url.split(".").at(-1);
				const message = {
					list_companies: expandFixture("F01"),
					get_preferences: { ok: false, code: "forbidden", retryable: false },
					get_context: {
						ok: false,
						code: "ledger_scope",
						state: "forbidden",
						retryable: false,
					},
				}[method];
				return { ok: true, json: async () => ({ message }) };
			})
		);
		await render();
		const panel = wrapper.get('[role="alert"]');
		expect(panel.get("h2").text()).toBe("Payment Calendar is unavailable");
		expect(panel.text()).toContain(
			"Your User Permissions limit the ledger entries that you can see. The Payment Calendar cannot show correct totals for these permissions. Use the Accounts Receivable and Accounts Payable reports."
		);
		expect(panel.find(".pcal2-reference").exists()).toBe(false);
		expect(wrapper.find(".pcal2-headline-value").exists()).toBe(false);
		expect(control("Retry")).toBeUndefined();
		expect(report).not.toHaveBeenCalled();
	});

	it("clears figures and closes the dialog on a ledger refusal", async () => {
		await render();
		await wrapper.get('[aria-current="date"]').trigger("click");
		document.querySelector("dialog[open] .pcal2-dtools button").click();
		await vi.waitFor(() =>
			expect(wrapper.findComponent({ name: "ListDialog" }).exists()).toBe(true)
		);
		wrapper.getComponent({ name: "ListDialog" }).vm.$emit("refused", "ledger_scope");
		await flushPromises();
		expect(wrapper.findComponent({ name: "ListDialog" }).exists()).toBe(false);
		expect(document.querySelector("dialog[open]")).toBeNull();
		expect(wrapper.find(".pcal2-headline-value").exists()).toBe(false);
		expect(wrapper.get('[role="alert"]').attributes("data-error-code")).toBe("ledger_scope");
	});

	it("focuses the title once on a chat hand-off and keeps the conversation ID", async () => {
		await render("", "", { fromChat: true, chatConv: "conv-1", position: 2 });
		expect(document.activeElement).toBe(wrapper.get("h1").element);
		expect(window.history.state.fromChat).toBeUndefined();
		expect(window.history.state).toMatchObject({ chatConv: "conv-1", position: 2 });
		wrapper.unmount();
		await render("", "", window.history.state);
		expect(document.activeElement).not.toBe(wrapper.get("h1").element);
	});

	it.each([{}, { chatConv: "" }, { chatConv: 1 }])(
		"keeps focus and hides Back to chat without a conversation ID (%j)",
		async (state) => {
			const focused = document.activeElement;
			await render("", "", state);
			expect(document.activeElement).toBe(focused);
			expect(control("Back to chat")).toBeUndefined();
		}
	);

	it("returns to the conversation in the history state", async () => {
		const router = await render("", "", { chatConv: "conv-1" });
		await control("Back to chat").trigger("click");
		await flushPromises();
		expect(router.currentRoute.value).toMatchObject({
			name: "Conversation",
			params: { id: "conv-1" },
		});
	});

	it("goes back in history when the previous entry is the conversation", async () => {
		const router = await render("", "", { chatConv: "conv-1", back: "/c/conv-1" });
		const back = vi.spyOn(router, "back");
		await control("Back to chat").trigger("click");
		await flushPromises();
		expect(back).toHaveBeenCalledOnce();
		expect(router.currentRoute.value.fullPath).toBe("/c/conv-1");
	});

	it("renders overview and server-ordered days, opens day details and restores keyboard focus", async () => {
		await render();
		// The crumbs sit in the left slot of the shared header.
		expect(wrapper.find("header .pcal2-crumbs").exists()).toBe(true);
		expect(wrapper.text()).toContain("₹5,44,633.88");
		expect(wrapper.text()).toContain("Due 5 to 31 Dec 2026");
		expect(wrapper.text()).toContain("Due after 31 Dec 2026");
		const day = wrapper.get('[aria-current="date"]');
		expect(day.attributes("data-date")).toBe("2026-12-05");
		expect(day.attributes("tabindex")).toBe("0");
		expect(day.attributes("aria-label")).toContain("Grand Total");
		day.element.focus();
		await day.trigger("keydown", { key: "ArrowRight" });
		expect(document.activeElement.dataset.date).toBe("2026-12-06");
		await day.trigger("click");
		expect(document.activeElement.textContent).toContain("Day Details");
		const dialog = document.querySelector("dialog[open]");
		expect(dialog.textContent).toContain("Purchase Invoices");
		dialog.querySelector(".pcal2-dtools button").click();
		await flushPromises();
		await vi.waitFor(() =>
			expect(wrapper.findComponent({ name: "ListDialog" }).exists()).toBe(true)
		);
		const dialogStub = wrapper.getComponent({ name: "ListDialog" });
		const list = dialogStub.vm.$props;
		expect(list.request).toMatchObject({
			kind: "day",
			side: "payable",
			date: "2026-12-05",
			view: "due",
		});
		expect(list.context.formats.currency.INR.decimals).toBe(2);
		dialogStub.vm.$emit("close");
		// The sheet returns one task later, so the Escape that closed the list cannot close it too.
		await nextTick();
		expect(document.querySelector("dialog[open]")).toBeNull();
		await flushPromises();
		expect(document.activeElement.textContent).toContain("View Invoices");
		document
			.querySelector("dialog[open]")
			.dispatchEvent(new Event("cancel", { cancelable: true }));
		await flushPromises();
		expect(document.querySelector("dialog[open]")).toBeNull();
		expect(document.activeElement).toBe(day.element);
	});

	it("keeps the query parameters in sync and opens Monthly Breakup from the selected basis", async () => {
		const router = await render(
			"?basis=posting&amountBasis=net&currency=party&ym=2026-11&display=list"
		);
		expect(router.currentRoute.value.query).toEqual({
			view: "posting",
			amount_basis: "net",
			currency: "party",
			ym: "2026-11",
			display: "list",
		});
		expect(wrapper.get("table").text()).toContain("Sales Net Total");
		await control("Grand Total").trigger("click");
		await flushPromises();
		expect(router.currentRoute.value.query.amount_basis).toBe("grand");
		expect(wrapper.get("table").text()).toContain("Sales Grand Total");
		await wrapper.get('button[aria-haspopup="dialog"]').trigger("click");
		expect(document.querySelector("dialog h2").textContent).toContain("Monthly Breakup");
	});

	it("keeps posting lists available under a Journal Entry mask and blocks dated payable buckets", async () => {
		await render("?ym=2026-11", "F32");
		const payable = wrapper.get('button[aria-label="View Invoices: Overdue Payables"]');
		expect(payable.element.disabled).toBe(true);
		const adjustments = wrapper.get('button[aria-label="View Payable adjustments"]');
		expect(adjustments.element.disabled).toBe(false);
		expect(wrapper.text()).toContain("You do not have permission to view Posting Date.");
		await adjustments.trigger("click");
		await vi.waitFor(() =>
			expect(wrapper.findComponent({ name: "ListDialog" }).exists()).toBe(true)
		);
		expect(wrapper.getComponent({ name: "ListDialog" }).vm.$props.request).toEqual({
			company: "Aerele Demo Pvt Ltd",
			kind: "adjustments",
			side: "payable",
		});
		await control("Posting Date").trigger("click");
		await flushPromises();
		expect(wrapper.find(".pcal2-tile-balance").exists()).toBe(true);
	});

	it("renders one Preparing banner and keeps full amounts visible", async () => {
		await render("", "F11");
		expect(wrapper.findAll("progress")).toHaveLength(1);
		expect(wrapper.get("progress").attributes("value")).toBe("42");
		expect(wrapper.text()).toContain(
			"Outstanding balances appear when the preparation above finishes."
		);
		expect(wrapper.get('.pcal2-day[data-date="2026-12-05"]').text()).toContain("Preparing…");
		expect(wrapper.get('.pcal2-day[data-date="2026-12-05"]').text()).toContain("₹");
	});

	it("shows the retry panel without a timestamp when data is unavailable", async () => {
		await render("", "F62");
		expect(wrapper.get('[role="alert"]').text()).toContain(
			"Unable to load payment data. Please try again."
		);
		expect(control("Retry").exists()).toBe(true);
		expect(wrapper.find(".pcal2-updated").exists()).toBe(false);
	});
	it("shows Hidden for a due date mask, keeps Adjustments and leaves updating_count as sent (F16)", async () => {
		await render("", "F16");
		for (const title of ["Overdue Payables", "Overdue Receivables"]) {
			const card = wrapper.get(`button[aria-label="View Invoices: ${title}"]`);
			expect(card.element.disabled).toBe(true);
			expect(card.element.closest("article").textContent).toContain("Hidden");
		}
		const payable = wrapper.findAll(".pcal2-open-grid .pcal2-card")[0];
		expect(payable.text()).toContain("Total OutstandingHidden");
		expect(payable.text()).not.toContain("₹0");
		const adjustments = wrapper.get('button[aria-label="View Payable adjustments"]');
		expect(adjustments.element.disabled).toBe(false);
		expect(payable.get(".pcal2-adjrow .pcal2-amt").text()).not.toBe("Hidden");
		expect(wrapper.text()).toContain("· updating amounts excluded");
		expect(wrapper.get('.pcal2-day[data-date="2026-12-05"]').text()).toContain("Hidden");
	});

	it("hides the payable open set when a Journal Entry posting date is masked and keeps the receivable side (F19)", async () => {
		await render("", "F19");
		expect(
			wrapper.get('button[aria-label="View Invoices: Overdue Payables"]').element.disabled
		).toBe(true);
		expect(
			wrapper.get('button[aria-label="View Invoices: Overdue Receivables"]').element.disabled
		).toBe(false);
		const payable = wrapper.findAll(".pcal2-open-grid .pcal2-card")[0];
		expect(payable.text()).toContain("You do not have permission to view Posting Date");
		expect(payable.text()).toContain("Total OutstandingHidden");
		expect(wrapper.get('button[aria-label="View Payable adjustments"]').element.disabled).toBe(
			false
		);
		expect(wrapper.text()).not.toContain("No invoices in this month.");
	});

	it("hides every payable open figure and refuses the Adjustments list when is_return is masked (F18)", async () => {
		await render("", "F18");
		const payable = wrapper.findAll(".pcal2-open-grid .pcal2-card")[0];
		expect(payable.get(".pcal2-adjrow .pcal2-amt").text()).toBe("Hidden");
		expect(payable.get(".pcal2-adjrow").text()).toContain("Hidden for your role");
		expect(wrapper.get('button[aria-label="View Payable adjustments"]').element.disabled).toBe(
			true
		);
		expect(
			wrapper.get('button[aria-label="View Receivable adjustments"]').element.disabled
		).toBe(false);
		expect(wrapper.text()).not.toContain("· updating amounts excluded");
	});

	it("leaves a forbidden side out of the day and month figures and does not claim an empty month (F26)", async () => {
		await render("", "F26");
		expect(wrapper.text()).toContain("Accounts Receivable is unavailable.");
		expect(wrapper.text()).not.toContain("No invoices in this month.");
		const quiet = wrapper.get('.pcal2-day[data-date="2026-12-01"]');
		expect(quiet.attributes("aria-label")).toMatch(/No invoices\.$/);
		const busy = wrapper.get('.pcal2-day[data-date="2026-12-02"]');
		expect(busy.attributes("aria-label")).toContain("Receive Hidden");
		expect(wrapper.get(".pcal2-open-grid .pcal2-card:nth-child(2)").text()).toContain(
			"You do not have access to Accounts Receivable"
		);
	});

	it.each([
		["F60", "The payment data request was invalid.", null],
		["F61", "You no longer have access to this financial view.", null],
		["F62", "Unable to load payment data. Please try again.", "Retry"],
		["F65", "Page updated.", "Reload"],
		["F66", "Unable to load payment data. Please try again.", "Retry"],
	])("shows the error panel for %s with the right button", async (fixture, text, action) => {
		await render("", fixture);
		const panel = wrapper.get('[role="alert"]');
		expect(panel.text()).toContain(text);
		expect(panel.findAll("button").map((button) => button.text())).toEqual(
			action ? [action] : []
		);
		expect(wrapper.find(".pcal2-updated").exists()).toBe(false);
	});

	it("shows the progress of a calculating month with the job text (F23)", async () => {
		await render("", "F23");
		expect(wrapper.get("progress").attributes("value")).toBe("42");
		expect(wrapper.find(".pcal2-legend strong").exists()).toBe(false);
	});

	it("shows the incomplete-data banner with Retry for a partial side (F29)", async () => {
		await render("?ym=2026-11", "F29");
		expect(wrapper.text()).toContain("Incomplete Data");
		expect(wrapper.text()).toContain(
			"Some records could not be loaded. Totals may be incomplete."
		);
		const retry = wrapper.findAll("button").filter((button) => button.text() === "Retry");
		expect(retry.length).toBeGreaterThan(0);
	});

	it("says a calendar is still updating when the server flags it overdue (F31)", async () => {
		await render("?ym=2026-11", "F31");
		expect(wrapper.get(".pcal2-calendar-stamp").text()).toContain("as of 12:20 · updating…");
	});

	it("shows the masked Net Total hint only while Net Total is the chosen amount (F28)", async () => {
		await render("?ym=2026-11&amountBasis=net", "F28");
		expect(wrapper.text()).toContain("You do not have permission to view Net Total.");
		expect(wrapper.text()).toContain("Select Grand Total to continue.");
		await control("Grand Total").trigger("click");
		await flushPromises();
		expect(wrapper.text()).toContain("You do not have permission to view Net Total.");
		expect(wrapper.text()).not.toContain("Select Grand Total to continue.");
	});

	it("names the error code in the panel, as a muted line and a data attribute", async () => {
		await render("", "F66");
		const panel = wrapper.get('[role="alert"]');
		expect(panel.attributes("data-error-code")).toBe("internal_error");
		expect(panel.get(".pcal2-reference").text()).toBe("Reference: internal_error");
	});

	it("shows a rounding row in Day Details, with the sign, when a side has a rounding amount", async () => {
		await render();
		await wrapper.get('[aria-current="date"]').trigger("click");
		const rows = [...document.querySelectorAll("dialog[open] dl > div")].map((row) =>
			row.textContent.replace(/\s+/g, " ").trim()
		);
		expect(rows).toContain("Rounding Adjustment\u2212₹0.07");
		expect(document.querySelector("dialog[open] .pcal2-round")).not.toBeNull();
	});

	it("shows the day net with a sign and an arrow in Day Details", async () => {
		await render();
		await wrapper.get('[aria-current="date"]').trigger("click");
		const net = document.querySelector("dialog[open] .pcal2-bigfig").textContent.trim();
		expect(net).toMatch(/^[▲▼] [+\u2212]₹/);
	});

	describe("grid keys", () => {
		const focused = () => document.activeElement.dataset.date;

		it("moves a week with ArrowDown and ArrowUp, and to the ends of the week with Home and End", async () => {
			await render();
			const day = wrapper.get('[data-date="2026-12-09"]');
			day.element.focus();
			await day.trigger("keydown", { key: "ArrowDown" });
			expect(focused()).toBe("2026-12-16");
			await wrapper.get('[data-date="2026-12-16"]').trigger("keydown", { key: "ArrowUp" });
			expect(focused()).toBe("2026-12-09");
			await wrapper.get('[data-date="2026-12-09"]').trigger("keydown", { key: "Home" });
			expect(focused()).toBe("2026-12-07");
			await wrapper.get('[data-date="2026-12-07"]').trigger("keydown", { key: "End" });
			expect(focused()).toBe("2026-12-13");
		});

		it("keeps the key for the browser when it is not a grid key", async () => {
			await render();
			const day = wrapper.get('[data-date="2026-12-09"]');
			day.element.focus();
			const event = new KeyboardEvent("keydown", {
				key: "a",
				bubbles: true,
				cancelable: true,
			});
			day.element.dispatchEvent(event);
			expect(event.defaultPrevented).toBe(false);
			expect(focused()).toBe("2026-12-09");
		});
	});
});
