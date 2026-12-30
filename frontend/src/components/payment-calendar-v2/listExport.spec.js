import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { pollExport, privateExportUrl, useListExport } from "./listExport.js";
import { exportList, getExportStatus } from "@/api/paymentCalendarV2";
import { expandFixture as fixture } from "@/api/paymentCalendarV2Stub";

vi.mock("@/api/paymentCalendarV2", async (load) => ({
	...(await load()),
	getExportStatus: vi.fn(),
	exportList: vi.fn(),
}));

const id = "pcx-7f3a9c2e41d84b0f";

describe("background export lifecycle", () => {
	beforeEach(() => {
		vi.useFakeTimers();
		vi.resetAllMocks();
	});
	afterEach(() => {
		window.dispatchEvent(new Event("pagehide"));
		vi.useRealTimers();
	});

	it("backs off after one minute and stops at 30 minutes", async () => {
		getExportStatus.mockResolvedValue(fixture("F52"));
		const onComplete = vi.fn(),
			onError = vi.fn(),
			onTimeout = vi.fn();
		pollExport(id, { onComplete, onError, onTimeout });
		await vi.advanceTimersByTimeAsync(60000);
		expect(getExportStatus).toHaveBeenCalledTimes(12);
		await vi.advanceTimersByTimeAsync(14999);
		expect(getExportStatus).toHaveBeenCalledTimes(12);
		await vi.advanceTimersByTimeAsync(1);
		expect(getExportStatus).toHaveBeenCalledTimes(13);
		await vi.advanceTimersByTimeAsync(29 * 60000 - 15000);
		expect(vi.getTimerCount()).toBe(0);
		expect(onComplete).not.toHaveBeenCalled();
		expect(onError).not.toHaveBeenCalled();
		expect(onTimeout).toHaveBeenCalledTimes(1);
	});

	it("keeps asking after a failure that can be tried again, and stops after one that cannot", async () => {
		getExportStatus
			.mockResolvedValueOnce({ ok: false, code: "network_error", retryable: true })
			.mockResolvedValueOnce(fixture("F54"));
		const onComplete = vi.fn();
		pollExport(id, { onComplete, onError: vi.fn() });
		await vi.advanceTimersByTimeAsync(10000);
		expect(getExportStatus).toHaveBeenCalledTimes(2);
		expect(onComplete).toHaveBeenCalledTimes(1);
		getExportStatus.mockResolvedValue({ ok: false, code: "forbidden", retryable: false });
		const onError = vi.fn();
		pollExport(id, { onComplete, onError });
		await vi.advanceTimersByTimeAsync(5000);
		expect(onError).toHaveBeenCalledWith("forbidden", undefined);
	});

	it.each([
		["F55", "export_not_permitted", "mask"],
		["F56", "not_found_or_expired", undefined],
	])("stops and reports fixture %s", async (fixtureId, code, cause) => {
		getExportStatus.mockResolvedValue(fixture(fixtureId));
		const onError = vi.fn();
		pollExport(id, { onError, onComplete: vi.fn() });
		await vi.advanceTimersByTimeAsync(10000);
		expect(getExportStatus.mock.calls).toEqual([[{ export_id: id }]]);
		expect(onError.mock.calls).toEqual([[code, cause]]);
	});

	describe.each(["inline", "worker", "poll refusal"])("%s export refusal", (path) => {
		it.each([
			[
				"invoice_export",
				"Export needs the Export permission on Sales Invoice. Ask your administrator.",
			],
			[
				"mask",
				"Field permissions prevent this export. Ask your administrator to check which fields you can view.",
			],
			[
				"row_gate",
				"You cannot access all records in this export. Ask your administrator to check which records you can view.",
			],
		])("uses the cause %s and the requested side", async (cause, text) => {
			const refusal = { ...fixture("F67"), cause };
			exportList.mockResolvedValue(path === "inline" ? refusal : fixture("F58"));
			getExportStatus.mockResolvedValue(
				path === "worker"
					? { ok: true, data: { state: "failed", code: refusal.code, cause } }
					: refusal
			);
			const showToast = vi.fn();
			await useListExport(null, showToast, vi.fn()).run({ side: "receivable" });
			if (path !== "inline") await vi.advanceTimersByTimeAsync(5000);
			expect(showToast).toHaveBeenLastCalledWith(text, null, "export_not_permitted");
		});
	});

	it("drops a response that arrives after the route has changed", async () => {
		let navigate, resolve;
		const removeHook = vi.fn();
		const router = {
			currentRoute: { value: { path: "/payment-calendar" } },
			afterEach(fn) {
				navigate = fn;
				return removeHook;
			},
		};
		getExportStatus.mockImplementation(
			() =>
				new Promise((done) => {
					resolve = done;
				})
		);
		const onComplete = vi.fn();
		pollExport(id, { router, onError: vi.fn(), onComplete });
		await vi.advanceTimersByTimeAsync(5000);
		navigate({ path: "/wiki" });
		resolve(fixture("F54"));
		await vi.advanceTimersByTimeAsync(0);
		expect(removeHook).toHaveBeenCalledTimes(1);
		expect(onComplete).not.toHaveBeenCalled();
	});

	it.each([false, true])("sends a ledger refusal to the dialog (poll: %s)", async (poll) => {
		const refusal = { ok: false, code: "ledger_scope", retryable: false };
		exportList.mockResolvedValue(poll ? fixture("F58") : refusal);
		getExportStatus.mockResolvedValue(refusal);
		const onRefused = vi.fn();
		const showToast = vi.fn();
		await useListExport(null, showToast, onRefused).run({});
		if (poll) await vi.advanceTimersByTimeAsync(5000);
		expect(onRefused.mock.calls).toEqual([["ledger_scope"]]);
		expect(showToast).toHaveBeenLastCalledWith(
			"Your User Permissions limit access to the ledger entries for this export. Ask your administrator.",
			null,
			"ledger_scope"
		);
	});

	it("shows a past ledger failure without refusing the calendar", async () => {
		exportList.mockResolvedValue(fixture("F58"));
		getExportStatus.mockResolvedValue({
			ok: true,
			data: { state: "failed", code: "ledger_scope" },
		});
		const onRefused = vi.fn();
		const showToast = vi.fn();
		await useListExport(null, showToast, onRefused).run({});
		await vi.advanceTimersByTimeAsync(5000);
		expect(onRefused).not.toHaveBeenCalled();
		expect(showToast).toHaveBeenLastCalledWith(
			"Your User Permissions limit access to the ledger entries for this export. Ask your administrator.",
			null,
			"ledger_scope"
		);
	});

	it("a stopped poll ignores an in-flight refusal", async () => {
		let resolve;
		getExportStatus.mockImplementation(() => new Promise((done) => (resolve = done)));
		const onError = vi.fn();
		const stop = pollExport(id, { onError });
		await vi.advanceTimersByTimeAsync(5000);
		stop?.();
		resolve({ ok: false, code: "ledger_scope", retryable: false });
		await vi.advanceTimersByTimeAsync(10000);
		expect(getExportStatus).toHaveBeenCalledOnce();
		expect(onError).not.toHaveBeenCalled();
	});

	it("accepts only the same site's private file path", () => {
		expect(privateExportUrl("/private/files/export.csv")).toBe(
			location.origin + "/private/files/export.csv"
		);
		expect(privateExportUrl("https://example.com/private/files/export.csv")).toBeNull();
		expect(privateExportUrl("/private/files/../../app")).toBeNull();
	});
});
