import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { defineComponent, nextTick, reactive, ref } from "vue";
import { flushPromises, mount } from "@vue/test-utils";
import ListDialog from "./ListDialog.vue";
import { expandFixture as fixture } from "@/api/paymentCalendarV2Stub";
import { exportList, getExportStatus, getList } from "@/api/paymentCalendarV2";
import { report } from "@/lib/errorReporter";
import { pushToast } from "@/notify/globalNotifier";

vi.mock("@/api/paymentCalendarV2", async (load) => ({
	...(await load()),
	getList: vi.fn(),
	exportList: vi.fn(),
	getExportStatus: vi.fn(),
}));
vi.mock("@/notify/globalNotifier", () => ({ pushToast: vi.fn() }));
vi.mock("@/lib/errorReporter", () => ({ report: vi.fn() }));

const request = {
	company: "Aerele Demo Pvt Ltd",
	kind: "day",
	view: "due",
	side: "payable",
	date: "2026-12-05",
};
const dialog = () => document.querySelector("[role=dialog]");
const button = (label) =>
	[...dialog().querySelectorAll("button")].find(
		(element) =>
			element.getAttribute("aria-label") === label || element.textContent.trim() === label
	);
const sort = () => dialog().querySelector("select");
const cells = (selector) =>
	[...dialog().querySelectorAll(selector)].map((node) => node.textContent.trim());
const text = () => dialog().textContent.replace(/\s+/g, " ").trim();

let host;
let wrapper;

async function show({ args = request, context = fixture("F02").data } = {}) {
	host = document.createElement("div");
	document.body.appendChild(host);
	wrapper = mount(
		defineComponent({
			components: { ListDialog },
			setup: () => ({ open: ref(false), args, context }),
			template: `
			<button id="list-opener" @click="open = true">View Invoices</button>
			<ListDialog v-if="open" :request="args" :context="context" @close="open = false" />
		`,
		}),
		{ attachTo: host }
	);
	const opener = host.querySelector("#list-opener");
	opener.focus();
	opener.click();
	await flushPromises();
	return opener;
}

describe("Payment Calendar v2 list dialog", () => {
	beforeEach(() => {
		vi.resetAllMocks();
		getList.mockResolvedValue(fixture("F40"));
	});
	afterEach(() => {
		wrapper?.unmount();
		host?.remove();
		vi.useRealTimers();
	});

	it("shows the contract rows, company total, sort, links and both side counts", async () => {
		await show();
		expect(getList).toHaveBeenCalledWith({ ...request, page_size: 25 });
		expect(button("Payable (3)")).toBeTruthy();
		expect(button("Receivable (2)")).toBeTruthy();
		expect(text()).toContain("View all 3 records");
		expect(text()).toContain("Showing 1–3 of 3");
		expect(cells("tfoot th, tfoot td")).toEqual([
			"Whole-list total (INR)",
			"₹3,03,669.31",
			"₹54,660.48",
			"₹3,58,329.72",
			"₹1,04,548.00",
		]);
		expect(text()).toContain("updating");
		expect(text()).toContain("incl. rounding −₹0.07");
		const voucher = dialog().querySelector('a[href="/app/purchase-invoice/PINV-26-04109"]');
		expect(voucher.target).toBe("_blank");
		expect(voucher.rel).toBe("noopener");
		expect(voucher.title).toBe("PINV-26-04109");
		expect(voucher.textContent.trim()).toBe(voucher.title);
		expect(voucher.tabIndex).toBe(0);
		expect(voucher.classList.contains("list-truncate")).toBe(true);
		const party = dialog().querySelector('a[href="/app/supplier/SUP-0004"]');
		expect(party.target).toBe("_blank");
		expect(party.title).toBe(party.textContent.trim());
		expect(party.tabIndex).toBe(0);
		expect(party.classList.contains("list-truncate")).toBe(true);
		getList.mockResolvedValueOnce({
			...fixture("F40"),
			data: { ...fixture("F40").data, side: "receivable" },
		});
		button("Receivable (2)").click();
		await flushPromises();
		expect(getList.mock.lastCall[0]).toMatchObject({ side: "receivable" });
		expect(button("Receivable (2)").getAttribute("aria-pressed")).toBe("true");
	});

	it("focuses the heading on open and restores the opener on Escape", async () => {
		const opener = await show();
		expect(dialog().getAttribute("aria-labelledby")).toBe(document.activeElement.id);
		expect(dialog().getAttribute("aria-modal")).toBe("true");
		document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
		await flushPromises();
		expect(dialog()).toBeNull();
		expect(document.activeElement).toBe(opener);
	});

	it("keeps the cursor opaque, uses the response page size, and restarts a stale cursor", async () => {
		const page = fixture("F41");
		getList
			.mockReset()
			.mockResolvedValueOnce(page)
			.mockResolvedValueOnce(fixture("F63"))
			.mockResolvedValueOnce({ ...page, data: { ...page.data, page: 1 } });
		const args = {
			company: request.company,
			kind: "month",
			view: "posting",
			side: "receivable",
			ym: "2026-11",
		};
		await show({ args });
		expect(text()).toContain("Showing 6–10 of 22");
		expect(text()).toContain("Page 2 of 5");
		button("Next").click();
		await flushPromises();
		expect(getList.mock.calls[1][0]).toMatchObject({
			cursor: page.data.next_cursor,
			page_size: 5,
		});
		expect(getList.mock.calls[2][0]).not.toHaveProperty("cursor");
		expect(text()).toContain("Showing 1–5 of 22");
	});

	it("disables a masked sort and displays the effective fallback", async () => {
		getList.mockResolvedValue(fixture("F47"));
		await show();
		expect(sort().value).toBe("date");
		expect(sort().querySelector('[value="outstanding"]').disabled).toBe(true);
		expect(dialog().querySelector("tbody").textContent).toContain("Hidden");
		sort().value = "party";
		sort().dispatchEvent(new Event("change", { bubbles: true }));
		await flushPromises();
		expect(getList.mock.lastCall[0]).toMatchObject({ sort: "party", order: "asc" });
	});

	it("shows party amounts by row and keeps the total in company currency", async () => {
		getList.mockResolvedValue(fixture("F43"));
		await show({
			args: { company: request.company, kind: "adjustments", side: "receivable" },
			context: { ...fixture("F02").data, currency: "party" },
		});
		expect(cells("thead th").slice(2, 5)).toEqual(["Posting Date", "Currency", "Net Total"]);
		expect(text()).toContain("Advance");
		expect(text()).toContain("Credit Note");
		expect(cells("tbody tr:nth-child(3) td").slice(3)).toEqual([
			"USD",
			"—",
			"—",
			"−$850.00",
			"−$850.00",
		]);
		expect(cells("tfoot th, tfoot td")).toEqual([
			"Whole-list total (INR)",
			"—",
			"—",
			"−₹4,55,680.26",
			"−₹4,55,680.26",
		]);
		expect(text()).toContain("Sorting uses INR amounts.");
	});

	it("shows the export permission reason and prevents the call", async () => {
		const context = fixture("F02").data;
		context.can_export.payable = false;
		await show({ context });
		const exportButton = button("Export CSV");
		expect(exportButton.disabled).toBe(true);
		expect(
			document
				.getElementById(exportButton.getAttribute("aria-describedby"))
				.textContent.trim()
		).toBe("Export needs the Export permission on Purchase Invoice. Ask your administrator.");
		exportButton.click();
		expect(exportList).not.toHaveBeenCalled();
	});

	it("makes a single background export, stops polling when the dialog closes", async () => {
		vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout", "Date"] });
		exportList.mockResolvedValue(fixture("F58"));
		getExportStatus
			.mockResolvedValueOnce(fixture("F53"))
			.mockResolvedValueOnce(fixture("F54"));
		await show();
		button("Export CSV").click();
		button("Export CSV").click();
		await flushPromises();
		expect(exportList).toHaveBeenCalledTimes(1);
		expect(exportList.mock.lastCall[0]).toMatchObject({
			...request,
			currency: "company",
			sort: "outstanding",
		});
		expect(text()).toContain(
			"you will get a Jarvis notification with the download link when it is ready"
		);
		expect(text()).not.toContain("email");
		await vi.advanceTimersByTimeAsync(5000);
		expect(getExportStatus).toHaveBeenCalledOnce();
		button("Close").click();
		await flushPromises();
		await vi.advanceTimersByTimeAsync(10000);
		expect(getExportStatus).toHaveBeenCalledOnce();
		expect(pushToast).not.toHaveBeenCalled();
	});

	it("does not start a poll when the export response arrives after close", async () => {
		vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout", "Date"] });
		let resolveExport;
		exportList.mockImplementation(() => new Promise((resolve) => (resolveExport = resolve)));
		getExportStatus.mockResolvedValue(fixture("F54"));
		await show();
		button("Export CSV").click();
		expect(exportList).toHaveBeenCalledOnce();
		button("Close").click();
		await flushPromises();
		resolveExport(fixture("F58"));
		await flushPromises();
		await vi.advanceTimersByTimeAsync(10000);
		expect(getExportStatus).not.toHaveBeenCalled();
	});

	it.each(["list", "export", "poll"])("emits a ledger refusal from %s", async (source) => {
		vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout", "Date"] });
		const refusal = { ok: false, code: "ledger_scope", retryable: false };
		if (source === "list") getList.mockResolvedValue(refusal);
		if (source === "export") exportList.mockResolvedValue(refusal);
		if (source === "poll") {
			exportList.mockResolvedValue(fixture("F58"));
			getExportStatus.mockResolvedValue(refusal);
		}
		await show();
		if (source !== "list") button("Export CSV").click();
		await flushPromises();
		if (source === "poll") await vi.advanceTimersByTimeAsync(5000);
		expect(wrapper.getComponent(ListDialog).emitted("refused")).toEqual([["ledger_scope"]]);
	});

	it("reports the server rate limit as a toast", async () => {
		exportList.mockResolvedValue(fixture("F64"));
		await show();
		button("Export CSV").click();
		await flushPromises();
		expect(dialog().querySelector(".list-toast").textContent).toContain(
			"Try again in a few minutes."
		);
	});

	it("shows the masked state for a null outstanding and total, never a computed figure (O30-1)", async () => {
		getList.mockResolvedValue(fixture("F47"));
		await show();
		expect(cells("tbody tr:nth-child(1) td").slice(3)).toEqual([
			"₹88,600.06",
			"₹15,948.01",
			"₹1,04,548.00incl. rounding −₹0.07",
			"Hidden",
		]);
		expect(cells("tfoot th, tfoot td")[4]).toBe("Hidden");
		expect(cells("tfoot th, tfoot td")[3]).toBe("₹3,58,329.72");
		expect(text()).not.toContain("updating");
	});

	it("keeps rows of a doctype that is not in the mask list, and fails closed on a null with no mask", async () => {
		const list = fixture("F40");
		list.data.access.payable.hidden = { outstanding: ["Journal Entry"] };
		list.data.rows[0].company.outstanding = null;
		getList.mockResolvedValue(list);
		await show();
		expect(cells("tbody tr:nth-child(1) td")[6]).toBe("Hidden");
		expect(cells("tbody tr:nth-child(2) td")[6]).toBe("₹0.00");
	});

	it("shows the server total of the whole list, not a sum of the rows on the page (O28-1)", async () => {
		getList.mockResolvedValue(fixture("F44"));
		await show({
			args: { company: request.company, kind: "overdue_and_today", side: "receivable" },
		});
		expect(text()).toContain("Showing 1–10 of 18");
		expect(cells("tfoot th, tfoot td")).toEqual([
			"Whole-list total (INR)",
			"₹8,23,888.88",
			"₹1,48,300.00",
			"₹9,72,188.90",
			"₹7,80,351.30",
		]);
	});

	it("shows Preparing in the cells and the footer while open figures are not ready", async () => {
		getList.mockResolvedValue(fixture("F46"));
		await show();
		expect(cells("tbody td:nth-child(7)")).toEqual(["preparing…", "preparing…", "preparing…"]);
		expect(cells("tfoot td")[3]).toBe("preparing…");
		expect(sort().querySelector('[value="outstanding"]').disabled).toBe(true);
	});

	it("shows the empty list, a zero footer and a disabled export", async () => {
		getList.mockResolvedValue(fixture("F48"));
		await show();
		expect(text()).toContain("No records found.");
		expect(text()).toContain("Showing 0 of 0");
		expect(button("Export CSV").disabled).toBe(true);
	});

	it("shows Hidden for party and party currency, in both currency modes", async () => {
		getList.mockResolvedValue({
			...fixture("F49"),
			data: { ...fixture("F49").data, kind: "day" },
		});
		await show({ context: { ...fixture("F02").data, currency: "party" } });
		const row = cells("tbody tr:nth-child(1) td");
		expect(row.slice(1, 2)).toEqual(["Hidden"]);
		expect(row.slice(3)).toEqual(["Hidden", "Hidden", "Hidden", "Hidden", "Hidden"]);
		expect(dialog().querySelector("tbody a[href*='/app/supplier']")).toBeNull();
		expect(cells("tfoot th, tfoot td")[1]).toBe("₹4,02,888.36");
	});

	it.each([
		["F68", "You do not have access to this side."],
		["F69", "You do not have permission to view this list."],
	])(
		"keeps the page and shows %s as a toast and a panel without a Retry",
		async (id, message) => {
			getList.mockResolvedValue(fixture(id));
			await show();
			expect(dialog().querySelector(".list-toast").textContent).toContain(message);
			expect(dialog().querySelector("[role=alert]").textContent).toContain(message);
			expect(button("Retry")).toBeUndefined();
			expect(button("Export CSV").disabled).toBe(true);
		}
	);

	it("offers Retry for a temporary failure and asks again with the same arguments", async () => {
		getList.mockResolvedValueOnce(fixture("F62")).mockResolvedValueOnce(fixture("F40"));
		await show();
		expect(dialog().querySelector("[role=alert]").textContent).toContain(
			"Unable to load payment data. Please try again."
		);
		button("Retry").click();
		await flushPromises();
		expect(getList.mock.calls[1]).toEqual(getList.mock.calls[0]);
		expect(text()).toContain("Showing 1–3 of 3");
	});

	it("lets the user choose a different sort when party names are hidden", async () => {
		const page = fixture("F40");
		getList
			.mockResolvedValueOnce({
				ok: false,
				code: "party_sort_masked",
				state: "invalid",
				retryable: false,
			})
			.mockResolvedValueOnce({
				...page,
				data: { ...page.data, sort: "date", order: "asc" },
			});
		await show({ args: { ...request, sort: "party" } });
		expect(dialog().querySelector("[role=alert]").textContent).toContain(
			"You cannot sort by Party because some party names are hidden. Choose a different sort."
		);
		expect(button("Retry")).toBeUndefined();
		expect(sort().disabled).toBe(false);
		expect(sort().querySelector('[value="party"]').disabled).toBe(true);

		sort().value = "date";
		sort().dispatchEvent(new Event("change", { bubbles: true }));
		await flushPromises();
		expect(getList.mock.lastCall[0]).toMatchObject({ sort: "date", order: "asc" });
		expect(dialog().querySelector("[role=alert]")).toBeNull();
		expect(sort().value).toBe("date");
	});

	it("keeps sort focus when Date replaces a masked Party sort", async () => {
		const page = fixture("F40");
		let resolvePage;
		getList
			.mockResolvedValueOnce({
				ok: false,
				code: "party_sort_masked",
				state: "invalid",
				retryable: false,
			})
			.mockImplementationOnce(() => new Promise((resolve) => (resolvePage = resolve)));
		await show({ args: { ...request, sort: "party" } });
		const select = sort();
		select.focus();
		expect(document.activeElement).toBe(select);

		select.value = "date";
		select.dispatchEvent(new Event("change", { bubbles: true }));
		await nextTick();
		// Chrome drops focus if the select becomes disabled. jsdom does not.
		expect(select.disabled).toBe(false);

		select.value = "outstanding";
		select.dispatchEvent(new Event("change", { bubbles: true }));
		expect(getList).toHaveBeenCalledTimes(2);
		resolvePage({ ...page, data: { ...page.data, sort: "date", order: "asc" } });
		await flushPromises();
		expect(document.activeElement).toBe(select);
		expect(select.value).toBe("date");
		expect(dialog().querySelectorAll("tbody tr")).toHaveLength(3);
	});

	it("keeps sort focus and blocks another sort while Date is calculating", async () => {
		vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout", "Date"] });
		const calculating = fixture("F45");
		const page = fixture("F40");
		getList
			.mockResolvedValueOnce({
				ok: false,
				code: "party_sort_masked",
				state: "invalid",
				retryable: false,
			})
			.mockResolvedValueOnce({
				...calculating,
				data: { ...calculating.data, sort: "date", order: "asc" },
			})
			.mockResolvedValueOnce({
				...page,
				data: { ...page.data, sort: "date", order: "asc" },
			});
		await show({ args: { ...request, sort: "party" } });
		const select = sort();
		select.focus();
		select.value = "date";
		select.dispatchEvent(new Event("change", { bubbles: true }));
		await flushPromises();
		expect(text()).toContain("Calculating… 42%");
		expect(select.disabled).toBe(false);

		select.value = "outstanding";
		select.dispatchEvent(new Event("change", { bubbles: true }));
		expect(getList).toHaveBeenCalledTimes(2);
		expect(getList).toHaveBeenNthCalledWith(2, {
			...request,
			page_size: 25,
			sort: "date",
			order: "asc",
		});
		expect(document.activeElement).toBe(select);

		await vi.advanceTimersByTimeAsync(2000);
		expect(getList).toHaveBeenCalledTimes(3);
		expect(getList.mock.calls[2]).toEqual(getList.mock.calls[1]);
		expect(document.activeElement).toBe(select);
		expect(select.value).toBe("date");
	});

	it.each([
		["F60", false],
		["F61", false],
		["F62", true],
		["F66", true],
	])("shows Retry for %s only when §8 says retryable (%s)", async (id, retryable) => {
		getList.mockResolvedValue(fixture(id));
		await show();
		expect(dialog().querySelector("[role=alert]")).not.toBeNull();
		expect(!!button("Retry")).toBe(retryable);
	});

	it("asks for a reload when the page is updated", async () => {
		getList.mockResolvedValue(fixture("F65"));
		await show();
		expect(text()).toContain("Page updated. Reload.");
		expect(button("Reload")).toBeTruthy();
		expect(button("Retry")).toBeUndefined();
	});

	it.each([
		[
			"F67",
			"You do not have permission to export this Payment Calendar list. Ask your administrator.",
		],
		["F68", "You do not have access to this side."],
		["F69", "You do not have permission to view this list."],
		["F62", "Unable to export payment data. Please try again."],
	])("reports the export error %s as a toast", async (id, message) => {
		exportList.mockResolvedValue(fixture(id));
		await show();
		button("Export CSV").click();
		await flushPromises();
		expect(dialog().querySelector(".list-toast").textContent).toContain(message);
	});

	it("names the invoice permission when the invoice check refuses the export", async () => {
		exportList.mockResolvedValue({ ...fixture("F67"), cause: "invoice_export" });
		await show();
		button("Export CSV").click();
		await flushPromises();
		expect(dialog().querySelector(".list-toast").textContent).toContain(
			"Export needs the Export permission on Purchase Invoice. Ask your administrator."
		);
	});

	it("tells the user about the email only when the server sends one (O28-2)", async () => {
		exportList.mockResolvedValue(fixture("F51"));
		getExportStatus.mockResolvedValue(fixture("F52"));
		await show();
		button("Export CSV").click();
		await flushPromises();
		expect(text()).toContain("we will email you a download link when it is ready");
		expect(text()).not.toContain("you will get a Jarvis notification");
	});

	it("switches the displayed currency and exports it without requesting the list again", async () => {
		exportList.mockResolvedValue(fixture("F51"));
		getExportStatus.mockResolvedValue(fixture("F52"));
		const context = reactive({ ...fixture("F02").data, currency: "company" });
		await show({ context });
		const company = button("Company Currency");
		const party = button("Party Currency");
		expect(company.closest('[role="group"]').getAttribute("aria-label")).toBe("Currency");
		expect(party.parentElement).toBe(company.parentElement);
		expect(company.title).toBe("All amounts in INR");
		expect(party.title).toBe("Invoice lists and CSV in each party's account currency");
		expect(company.getAttribute("aria-pressed")).toBe("true");
		expect(party.getAttribute("aria-pressed")).toBe("false");

		party.focus();
		party.click();
		expect(wrapper.getComponent(ListDialog).emitted("currency")).toEqual([["party"]]);
		context.currency = "party";
		await nextTick();
		expect(company.getAttribute("aria-pressed")).toBe("false");
		expect(party.getAttribute("aria-pressed")).toBe("true");
		expect(document.activeElement).toBe(party);
		expect(cells("thead th")).toContain("Currency");
		expect(getList).toHaveBeenCalledTimes(1);

		button("Export CSV").click();
		await flushPromises();
		expect(exportList.mock.lastCall[0]).toMatchObject({ currency: "party" });
	});

	it("polls calculating data with identical args and displays the finished list", async () => {
		vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout", "Date"] });
		vi.spyOn(document, "hidden", "get").mockReturnValue(false);
		getList.mockResolvedValueOnce(fixture("F45")).mockResolvedValueOnce(fixture("F40"));
		await show();
		expect(text()).toContain("Calculating… 42%");
		await vi.advanceTimersByTimeAsync(1999);
		expect(getList).toHaveBeenCalledTimes(1);
		await vi.advanceTimersByTimeAsync(1);
		expect(getList.mock.calls[1]).toEqual(getList.mock.calls[0]);
		expect(text()).toContain("Showing 1–3 of 3");
		vi.restoreAllMocks();
	});

	describe("a refresh that fails while the rows are on the screen", () => {
		const refreshing = () => {
			const list = fixture("F40");
			list.data.state = "refreshing";
			return list;
		};
		const network = { ok: false, code: "network_error", state: "failed", retryable: true };

		it("keeps the rows, says the data is old and offers Retry, then clears the line when a read works", async () => {
			vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout", "Date"] });
			getList.mockResolvedValueOnce(refreshing()).mockResolvedValueOnce(network);
			await show();
			await vi.advanceTimersByTimeAsync(15000);
			expect(text()).toContain("Showing 1–3 of 3");
			expect(text()).toContain("Could not refresh. Showing data as of 13:08.");
			expect(dialog().querySelector("[role=alert]")).toBeNull();
			getList.mockResolvedValueOnce(fixture("F40"));
			button("Retry").click();
			await flushPromises();
			expect(text()).not.toContain("Could not refresh");
			expect(text()).toContain("Showing 1–3 of 3");
		});

		it("retries by itself after 15 s and ends with the old rows still shown", async () => {
			vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout", "Date"] });
			getList.mockResolvedValueOnce(refreshing()).mockResolvedValue(network);
			await show();
			await vi.advanceTimersByTimeAsync(15000 + 15000 + 30000 + 60000 + 10 * 60000);
			// first read, the refresh read, and three retries
			expect(getList).toHaveBeenCalledTimes(5);
			expect(text()).toContain("Showing 1–3 of 3");
			expect(text()).toContain("Could not refresh");
		});

		it("shows the error panel when the first read fails and there is nothing to keep", async () => {
			getList.mockResolvedValue(network);
			await show();
			expect(dialog().querySelector("[role=alert]")).not.toBeNull();
			expect(text()).not.toContain("Could not refresh");
		});
	});

	it("names the error code in the panel and in the toast, so support can find it", async () => {
		getList.mockResolvedValue(fixture("F68"));
		await show();
		expect(dialog().querySelector("[role=alert]").getAttribute("data-error-code")).toBe(
			"side_forbidden"
		);
		expect(dialog().querySelector("[role=alert]").textContent).toContain(
			"Reference: side_forbidden"
		);
		const toast = dialog().querySelector(".list-toast");
		expect(toast.getAttribute("data-error-code")).toBe("side_forbidden");
		expect(toast.textContent).toContain("Reference: side_forbidden");
	});

	it("keeps the export-ready toast, with its link, until the user dismisses it", async () => {
		vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout", "Date"] });
		exportList.mockResolvedValue(fixture("F58"));
		getExportStatus.mockResolvedValue(fixture("F54"));
		await show();
		button("Export CSV").click();
		await flushPromises();
		await vi.advanceTimersByTimeAsync(5000);
		expect(dialog().querySelector(".list-toast a").textContent).toContain("Download CSV");
		await vi.advanceTimersByTimeAsync(60000);
		expect(dialog().querySelector(".list-toast a")).not.toBeNull();
		button("Dismiss message").click();
		await flushPromises();
		expect(dialog().querySelector(".list-toast")).toBeNull();
	});

	it("lets a message without a link go after seven seconds", async () => {
		vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout", "Date"] });
		exportList.mockResolvedValue(fixture("F67"));
		await show();
		button("Export CSV").click();
		await flushPromises();
		expect(dialog().querySelector(".list-toast")).not.toBeNull();
		await vi.advanceTimersByTimeAsync(7000);
		expect(dialog().querySelector(".list-toast")).toBeNull();
	});

	it("saves a small export as a file and names it, with no background job", async () => {
		const create = vi.fn(() => "blob:csv");
		vi.stubGlobal(
			"URL",
			Object.assign(URL, { createObjectURL: create, revokeObjectURL: vi.fn() })
		);
		exportList.mockResolvedValue({
			ok: true,
			data: {
				mode: "file",
				blob: new Blob(["x"]),
				filename: "due-on-2026-12-05-payable.csv",
			},
		});
		await show();
		button("Export CSV").click();
		await flushPromises();
		expect(create).toHaveBeenCalledTimes(1);
		expect(text()).toContain("Exported to due-on-2026-12-05-payable.csv");
		expect(getExportStatus).not.toHaveBeenCalled();
		vi.unstubAllGlobals();
	});

	it("reports an export answer of an unknown kind and tells the user", async () => {
		exportList.mockResolvedValue({ ok: true, data: { mode: "something" } });
		await show();
		button("Export CSV").click();
		await flushPromises();
		expect(report).toHaveBeenCalledWith(
			expect.objectContaining({ error_class: "PaymentCalendarExport" })
		);
		expect(dialog().querySelector(".list-toast").getAttribute("data-error-code")).toBe(
			"internal_error"
		);
	});

	it("restarts the first page when the cursor does not fit, and does not close the list", async () => {
		getList.mockResolvedValueOnce(fixture("F63")).mockResolvedValueOnce(fixture("F40"));
		await show({ args: { ...request, cursor: "old" } });
		expect(getList.mock.calls[1][0].cursor).toBeUndefined();
		expect(dialog()).not.toBeNull();
		expect(text()).toContain("Showing 1–3 of 3");
	});
});
