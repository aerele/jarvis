import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { report } from "@/lib/errorReporter";
import {
	exportList,
	getCalendar,
	getContext,
	getExportStatus,
	getList,
	getOverview,
	REQUEST_TIMEOUT_MS,
} from "./paymentCalendarV2";
import { expandFixture } from "./paymentCalendarV2Stub";

vi.mock("@/lib/errorReporter", () => ({ report: vi.fn() }));

const company = "Aerele Demo Pvt Ltd";
const listArgs = { company, kind: "day", view: "due", side: "payable", date: "2026-12-05" };
const setFixture = (id) => window.history.replaceState({}, "", "/?pcal_stub=" + id);

function bytesOf(blob) {
	return new Promise((resolve, reject) => {
		const reader = new FileReader();
		reader.onload = () => resolve(new Uint8Array(reader.result));
		reader.onerror = reject;
		reader.readAsArrayBuffer(blob);
	});
}

beforeEach(() => vi.mocked(report).mockClear());
afterEach(() => {
	window.history.replaceState({}, "", "/");
	vi.unstubAllEnvs();
	vi.unstubAllGlobals();
	vi.useRealTimers();
});

describe("Payment Calendar v2 client over the contract fixtures (development)", () => {
	beforeEach(() => {
		vi.stubEnv("DEV", true);
		vi.stubEnv("VITE_PCAL_V2_STUB", "1");
	});

	it("uses the stub only with the flag", async () => {
		const fetch = vi.fn();
		vi.stubGlobal("fetch", fetch);
		setFixture("F49");
		await expect(getList(listArgs)).resolves.toEqual(expandFixture("F49"));
		expect(fetch).not.toHaveBeenCalled();
	});

	it("loads the requested contract fixture and expands the side mask without changing the base", async () => {
		setFixture("F26");
		const context = await getContext({ company });
		const calendar = await getCalendar({
			company: context.data.company.name,
			view: "due",
			ym: "2026-12",
		});
		expect(context.data.access.receivable.status).toBe("forbidden");
		expect(calendar.data.is_empty).toBe(false);
		expect(calendar.data.days[4].receivable).toBeNull();
		expect(calendar.data.days[4].difference.grand).toBeNull();
		expect(expandFixture("F20").data.days[4].receivable.count).toBeGreaterThan(0);
	});

	it("also accepts the contract's ?pcalStub switch", async () => {
		window.history.replaceState({}, "", "/?pcalStub=F27");
		const calendar = await getCalendar({ company, view: "due", ym: "2026-12" });
		expect(calendar.data.is_empty).toBeNull();
		expect(calendar.data.days[4].payable.count).toBeNull();
	});

	it("applies explicit replacements after merging overlays", () => {
		expect(expandFixture("F48").data.formats).toEqual({});
		expect(expandFixture("F48").data.rows).toEqual([]);
	});

	it("preserves the posting calendar under a Journal Entry mask and refuses its due lists", async () => {
		setFixture("F32");
		const posting = await getCalendar({ company, view: "posting", ym: "2026-11" });
		const due = await getCalendar({ company, view: "due", ym: "2026-12" });
		expect(posting.data.month).toEqual(expandFixture("F21").data.month);
		expect(due.data.days.every((day) => day.payable.count === null)).toBe(true);
		expect((await getList(listArgs)).code).toBe("hidden_by_mask");
		expect((await exportList(listArgs)).code).toBe("hidden_by_mask");
	});

	it("serves the contract default, overlays and list errors", async () => {
		await expect(getList(listArgs)).resolves.toEqual(expandFixture("F40"));
		setFixture("F49");
		const masked = await getList(listArgs);
		expect(masked.data.formats).toEqual({});
		expect(
			masked.data.rows.every(
				({ party, party_name, party_currency }) =>
					party === null && party_name === null && party_currency === null
			)
		).toBe(true);
		setFixture("F64");
		await expect(exportList({ ...listArgs, currency: "company" })).resolves.toEqual(
			expandFixture("F64")
		);
		await expect(getList(listArgs)).resolves.toEqual(expandFixture("F40"));
	});

	it("pages with opaque cursors and restarts on a cursor that does not fit", async () => {
		const selection = {
			company,
			kind: "month",
			view: "posting",
			ym: "2026-11",
			side: "receivable",
			sort: "date",
			order: "asc",
			page_size: 5,
		};
		setFixture("F41");
		const page2 = (await getList(selection)).data;
		expect(page2).toEqual(expandFixture("F41").data);
		const page3 = (await getList({ ...selection, cursor: page2.next_cursor })).data;
		expect(page3).toMatchObject({ page: 3, total: 22 });
		expect(page3.rows).toHaveLength(5);
		await expect(
			getList({ ...selection, sort: "party", cursor: page2.next_cursor })
		).resolves.toEqual(expandFixture("F63"));
	});

	it("serves F50 and F57 as the contract bytes, with BOM and CRLF, as one file shape", async () => {
		for (const id of ["F50", "F57"]) {
			setFixture(id);
			const { data } = await exportList({ ...listArgs, currency: "company" });
			expect(data).toMatchObject({
				mode: "file",
				filename: expandFixture(id).data.filename,
			});
			expect(data.blob.type).toBe("text/csv;charset=utf-8");
			const bytes = await bytesOf(data.blob);
			expect([...bytes.slice(0, 3)]).toEqual([0xef, 0xbb, 0xbf]);
			expect(new TextDecoder().decode(bytes)).toBe(
				expandFixture(id).data.csv.replace(/^\uFEFF/, "")
			);
		}
	});

	it("exports only the selected party currency and keeps updating and preparing", async () => {
		const party = await exportList({ ...listArgs, currency: "party" });
		const csv = new TextDecoder().decode(await bytesOf(party.data.blob));
		expect(csv).toContain('1075.00,193.50,1268.50,0.00,"USD"');
		expect(csv).toContain(',"updating","INR"');
		setFixture("F46");
		const preparing = await exportList({ ...listArgs, currency: "company" });
		const prepared = new TextDecoder().decode(await bytesOf(preparing.data.blob));
		expect(prepared.match(/,"preparing","INR"/g)).toHaveLength(3);
	});

	it("serves the background statuses and keeps the notification when no email is set up", async () => {
		setFixture("F58");
		const { data } = await exportList({ ...listArgs, currency: "company" });
		expect(data.notify).toEqual({ notification: true, email: false });
		for (const id of ["F52", "F53", "F54"]) {
			await expect(getExportStatus({ export_id: data.export_id })).resolves.toEqual(
				expandFixture(id)
			);
		}
	});
});

describe("Payment Calendar v2 endpoint transport (contract section 8)", () => {
	function answer({ status = 200, body, type = "application/json", headers = {} } = {}) {
		return {
			ok: status >= 200 && status < 300,
			status,
			headers: new Headers({ "Content-Type": type, ...headers }),
			json: async () => {
				if (body === undefined) throw new SyntaxError("not json");
				return body;
			},
			blob: async () => new Blob(["csv"]),
		};
	}
	function production(fetchImpl) {
		vi.stubEnv("DEV", false);
		vi.stubEnv("VITE_PCAL_V2_STUB", undefined);
		const fetch = vi.fn(fetchImpl);
		vi.stubGlobal("fetch", fetch);
		return fetch;
	}

	it.each(["invoice_export", "mask", "row_gate"])(
		"carries the export refusal cause %s from the response header",
		async (cause) => {
			const message = expandFixture("F67");
			production(async () =>
				answer({
					body: { message },
					headers: { "X-Payment-Calendar-Export-Cause": cause },
				})
			);
			await expect(exportList(listArgs)).resolves.toEqual({ ...message, cause });
		}
	);

	it("uses the real endpoint in dev without the flag", async () => {
		setFixture("F49");
		const message = { ok: true, data: { schema: 2 } };
		const fetch = production(async () => answer({ body: { message } }));
		vi.stubEnv("DEV", true);
		for (const flag of [undefined, "0", "true"]) {
			vi.stubEnv("VITE_PCAL_V2_STUB", flag);
			const result = await getList(listArgs);
			expect(fetch).toHaveBeenLastCalledWith(
				"/api/method/jarvis.payment_calendar.api_v2.get_list",
				expect.objectContaining({ method: "POST" })
			);
			expect(result).toEqual(message);
		}
		expect(fetch).toHaveBeenCalledTimes(3);
	});

	it("posts the whitelisted arguments with the CSRF header, or an empty one", async () => {
		const fetch = production(async () =>
			answer({ body: { message: { ok: true, data: { schema: 2 } } } })
		);
		delete window.csrf_token;
		await getOverview({ company, refresh: 1, extra: "dropped" });
		const [url, options] = fetch.mock.lastCall;
		expect(url).toBe("/api/method/jarvis.payment_calendar.api_v2.get_overview");
		expect(options.method).toBe("POST");
		expect(options.headers["X-Frappe-CSRF-Token"]).toBe("");
		expect(JSON.parse(options.body)).toEqual({ company, refresh: 1 });
		window.csrf_token = "token-1";
		await getOverview({ company, refresh: 0 });
		expect(fetch.mock.lastCall[1].headers["X-Frappe-CSRF-Token"]).toBe("token-1");
		delete window.csrf_token;
	});

	it("turns another schema into page_updated and reports it", async () => {
		production(async () => answer({ body: { message: { ok: true, data: { schema: 1 } } } }));
		await expect(getOverview({ company, refresh: 0 })).resolves.toMatchObject({
			ok: false,
			code: "page_updated",
			state: "reload",
			retryable: false,
		});
		expect(report).toHaveBeenCalledWith(
			expect.objectContaining({ error_code: "page_updated" })
		);
	});

	it.each([
		[401, "forbidden", "forbidden", false],
		[403, "forbidden", "forbidden", false],
		[429, "rate_limited", "unavailable", true],
		[500, "internal_error", "failed", true],
		[502, "internal_error", "failed", true],
	])(
		"maps HTTP %s with a body that is not JSON to %s",
		async (status, code, state, retryable) => {
			production(async () => answer({ status }));
			await expect(getOverview({ company })).resolves.toEqual({
				ok: false,
				code,
				state,
				retryable,
			});
			const expected = ["forbidden", "rate_limited"].includes(code);
			expect(report).toHaveBeenCalledTimes(expected ? 0 : 1);
		}
	);

	it("reports internal_error when the response has no valid envelope", async () => {
		production(async () => answer({ body: { message: "<html>" } }));
		await expect(getOverview({ company })).resolves.toMatchObject({ code: "internal_error" });
		expect(report).toHaveBeenCalledTimes(1);
	});

	it("reports internal_error when the response body contains malformed JSON", async () => {
		production(async () => answer());
		await expect(getOverview({ company })).resolves.toMatchObject({ code: "internal_error" });
		expect(report).toHaveBeenCalledTimes(1);
		expect(report).toHaveBeenCalledWith(
			expect.objectContaining({
				error_code: "internal_error",
				message: "get_overview: SyntaxError",
			})
		);
	});

	it("returns network_error without a report when the browser is offline", async () => {
		production(async () => {
			throw new TypeError("Failed to fetch");
		});
		const online = vi.spyOn(navigator, "onLine", "get").mockReturnValue(false);
		await expect(getOverview({ company })).resolves.toMatchObject({
			code: "network_error",
			retryable: true,
		});
		online.mockRestore();
		expect(report).not.toHaveBeenCalled();
	});

	it("returns network_error without a report when fetch rejects with TypeError while online", async () => {
		const online = vi.spyOn(navigator, "onLine", "get").mockReturnValue(true);
		production(async () => {
			throw new TypeError("Failed to fetch");
		});
		const result = await getOverview({ company });
		online.mockRestore();
		expect(result).toMatchObject({ ok: false, code: "network_error" });
		expect(report).not.toHaveBeenCalled();
	});

	it.each([
		["JSON", "application/json", "json", () => getOverview({ company })],
		["export JSON", "application/json", "json", () => exportList(listArgs)],
		["export CSV", "text/csv", "blob", () => exportList(listArgs)],
	])(
		"returns network_error without a report when the %s reader rejects with TypeError",
		async (_label, type, reader, load) => {
			production(async () => ({
				...answer({ type }),
				[reader]: vi.fn().mockRejectedValue(new TypeError("Connection lost")),
			}));
			await expect(load()).resolves.toEqual({
				ok: false,
				code: "network_error",
				state: "failed",
				retryable: true,
			});
			expect(report).not.toHaveBeenCalled();
		}
	);

	it("reports network_error when the body reader rejects with TypeError after the timeout", async () => {
		vi.useFakeTimers();
		production(async (_url, { signal }) => ({
			...answer(),
			json: () =>
				new Promise((_resolve, reject) =>
					signal.addEventListener("abort", () => reject(new TypeError("aborted")))
				),
		}));
		const pending = getOverview({ company });
		await vi.advanceTimersByTimeAsync(REQUEST_TIMEOUT_MS);
		await expect(pending).resolves.toEqual({
			ok: false,
			code: "network_error",
			state: "failed",
			retryable: true,
		});
		expect(report).toHaveBeenCalledTimes(1);
		expect(report).toHaveBeenCalledWith(
			expect.objectContaining({
				error_code: "network_error",
				message: "get_overview: TypeError",
			})
		);
	});

	it("returns network_error without a report when the body reader rejects with AbortError", async () => {
		production(async () => ({
			...answer(),
			json: vi.fn().mockRejectedValue(new DOMException("aborted", "AbortError")),
		}));
		await expect(getOverview({ company })).resolves.toEqual({
			ok: false,
			code: "network_error",
			state: "failed",
			retryable: true,
		});
		expect(report).not.toHaveBeenCalled();
	});

	it("reports internal_error when a successful response has a null JSON body", async () => {
		production(async () => answer({ body: null }));
		await expect(getOverview({ company })).resolves.toMatchObject({
			ok: false,
			code: "internal_error",
		});
		expect(report).toHaveBeenCalledTimes(1);
		expect(report).toHaveBeenCalledWith(
			expect.objectContaining({
				error_code: "internal_error",
				message: "get_overview: TypeError",
			})
		);
	});

	it("reports a request that gets no answer after the timeout", async () => {
		vi.useFakeTimers();
		production(
			(url, { signal }) =>
				new Promise((resolve, reject) =>
					signal.addEventListener("abort", () => reject(new TypeError("aborted")))
				)
		);
		const pending = getOverview({ company });
		await vi.advanceTimersByTimeAsync(REQUEST_TIMEOUT_MS - 1);
		let settled = false;
		pending.then(() => (settled = true));
		await vi.advanceTimersByTimeAsync(0);
		expect(settled).toBe(false);
		await vi.advanceTimersByTimeAsync(1);
		await expect(pending).resolves.toMatchObject({ code: "network_error" });
		expect(report).toHaveBeenCalledTimes(1);
		expect(report).toHaveBeenCalledWith(
			expect.objectContaining({ error_code: "network_error" })
		);
	});

	it("downloads the unchanged file, keeping only an allowed file name", async () => {
		const fetch = production(async () =>
			answer({
				type: "text/csv; charset=utf-8",
				headers: {
					"Content-Disposition": 'attachment; filename="due-on-2026-12-05-payable.csv"',
				},
			})
		);
		const result = await exportList({
			...listArgs,
			currency: "party",
			cursor: "x",
			page_size: 100,
		});
		expect(result).toEqual({
			ok: true,
			data: {
				mode: "file",
				blob: expect.any(Blob),
				filename: "due-on-2026-12-05-payable.csv",
			},
		});
		expect(JSON.parse(fetch.mock.lastCall[1].body)).toEqual({
			...listArgs,
			currency: "party",
		});
		for (const name of ["../x.csv", "a b.csv", "x.csv.exe", "a;b.csv", "x.CSV%00"]) {
			fetch.mockResolvedValue(
				answer({
					type: "text/csv",
					headers: { "Content-Disposition": `attachment; filename="${name}"` },
				})
			);
			const { data } = await exportList(listArgs);
			expect(data.filename).toBeUndefined();
		}
	});

	it("reads the envelope of a background export and refuses any other type", async () => {
		const background = expandFixture("F51");
		const fetch = production(async () => answer({ body: { message: background } }));
		await expect(exportList(listArgs)).resolves.toEqual(background);
		fetch.mockResolvedValue(answer({ type: "text/html", body: {} }));
		await expect(exportList(listArgs)).resolves.toMatchObject({ code: "internal_error" });
		fetch.mockResolvedValue(answer({ status: 429 }));
		await expect(exportList(listArgs)).resolves.toMatchObject({ code: "rate_limited" });
	});

	it("does not send the stub switch in production", async () => {
		setFixture("F64");
		const fetch = production(async () =>
			answer({ body: { message: { ok: true, data: { schema: 2 } } } })
		);
		vi.stubEnv("VITE_PCAL_V2_STUB", "1");
		await getList(listArgs);
		expect(fetch).toHaveBeenCalledTimes(1);
		expect(fetch.mock.lastCall[0]).not.toContain("pcal_stub");
	});
});
