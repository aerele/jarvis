import { report } from "@/lib/errorReporter";

const PREFIX = "jarvis.payment_calendar.api_v2.";
// These reads carry `schema: 2` (contract 1.2). Any other value is a page from another build.
const SCHEMA_METHODS = ["get_context", "get_overview", "get_calendar", "get_list"];
const FILE_NAME = /\bfilename="?([a-z0-9_-]+\.csv)"?(?:;|$)/i;

export const REQUEST_TIMEOUT_MS = 60000;
export const SIDES = ["payable", "receivable"];
export const VIEWS = ["due", "posting"];
export const AMOUNT_BASES = ["net", "grand"];
export const CURRENCY_MODES = ["company", "party"];
export const LIST_KINDS = ["day", "month", "overdue_and_today", "open_bucket", "adjustments"];
export const BUCKETS = ["overdue", "this_month", "after_this_month", "no_due_date"];
export const SORT_FIELDS = ["outstanding", "date", "party"];
export const SORT_ORDERS = ["asc", "desc"];
export const PAGE_SIZE = 25;

// Failures the client makes up (contract section 8). A refusal the user can cause is not reported.
const FAILURES = {
	ledger_scope: { state: "forbidden", retryable: false },
	forbidden: { state: "forbidden", retryable: false },
	rate_limited: { state: "unavailable", retryable: true },
	page_updated: { state: "reload", retryable: false },
	network_error: { state: "failed", retryable: true },
	internal_error: { state: "failed", retryable: true },
};
const EXPECTED = ["forbidden", "ledger_scope", "rate_limited"];

export const listCompanies = ({ txt, cursor, page_size } = {}) =>
	request("list_companies", {
		txt: typeof txt === "string" ? txt.slice(0, 140) : undefined,
		cursor,
		page_size: pageSize(page_size, 50),
	});
export const getContext = ({ company }) => request("get_context", { company });
export const getPreferences = () => request("get_preferences");
export const setPreferences = ({ company, view, amount_basis, currency }) =>
	request("set_preferences", {
		company,
		view: allowed(VIEWS, view),
		amount_basis: allowed(AMOUNT_BASES, amount_basis),
		currency: allowed(CURRENCY_MODES, currency),
	});
export const getOverview = ({ company, refresh }) =>
	request("get_overview", { company, refresh: allowed([0, 1], refresh) });
export const getCalendar = ({ company, view, ym }) =>
	request("get_calendar", { company, view: allowed(VIEWS, view), ym });
export const getList = (args) =>
	request("get_list", {
		...listArgs(args),
		cursor: args.cursor,
		page_size: pageSize(args.page_size),
	});
// A small export answers {ok, data: {mode: "file", blob, filename}}; a large one {mode: "background", ...}.
export const exportList = (args) =>
	request("export_list", {
		...listArgs(args),
		currency: allowed(CURRENCY_MODES, args.currency),
	});
export const getExportStatus = ({ export_id }) => request("get_export_status", { export_id });

async function request(method, args = {}) {
	const payload = Object.fromEntries(Object.entries(args).filter(([, value]) => value != null));
	try {
		const result =
			import.meta.env.DEV && import.meta.env.VITE_PCAL_V2_STUB === "1"
				? await (await import("./paymentCalendarV2Stub.js")).stubRequest(method, payload)
				: await send(method, payload);
		return checked(method, result);
	} catch (error) {
		return failure("internal_error", `${method}: ${error?.name}`);
	}
}

// Every method goes through `fetch`: frappe-ui `call` cannot be aborted, and it hides the HTTP status of
// a refusal that is not JSON (a proxy's 403 or 429 page).
async function send(method, args) {
	const controller = new AbortController();
	let timedOut = false;
	const timer = setTimeout(() => {
		timedOut = true;
		controller.abort();
	}, REQUEST_TIMEOUT_MS);
	async function readBody(read, onSuccess) {
		let body;
		try {
			body = await read();
		} catch (error) {
			if (error?.name === "TypeError" || error?.name === "AbortError") {
				return failure("network_error", `${method}: ${error.name}`, {
					reportError: timedOut,
				});
			}
			throw error;
		}
		return onSuccess(body);
	}

	try {
		const options = {
			method: "POST",
			credentials: "same-origin",
			headers: {
				Accept: "application/json",
				"Content-Type": "application/json",
				"X-Frappe-CSRF-Token": window.csrf_token || "",
			},
			body: JSON.stringify(args),
			signal: controller.signal,
		};
		let response;
		try {
			response = await fetch("/api/method/" + PREFIX + method, options);
		} catch (error) {
			return failure("network_error", `${method}: ${error?.name}`, {
				reportError: timedOut,
			});
		}
		if (!response.ok) return statusFailure(method, response.status);
		if (method === "export_list") return await exportBody(response, readBody);
		return await readBody(
			() => response.json(),
			(body) => body.message
		);
	} catch (error) {
		return failure("internal_error", `${method}: ${error?.name}`);
	} finally {
		clearTimeout(timer);
	}
}

// text/csv is the file. application/json is the envelope of a background export or of a refusal.
async function exportBody(response, readBody) {
	const type = response.headers.get("Content-Type")?.split(";")[0].trim().toLowerCase();
	if (type === "text/csv") {
		const filename = FILE_NAME.exec(response.headers.get("Content-Disposition") || "")?.[1];
		return readBody(
			() => response.blob(),
			(blob) => ({ ok: true, data: { mode: "file", blob, filename } })
		);
	}
	if (type === "application/json")
		return readBody(
			() => response.json(),
			(body) => {
				const result = body.message;
				const cause = response.headers.get("X-Payment-Calendar-Export-Cause");
				return result?.code === "export_not_permitted" && cause
					? { ...result, cause }
					: result;
			}
		);
	return failure("internal_error", "export_list: unexpected content type");
}

function checked(method, result) {
	if (typeof result?.ok !== "boolean")
		return failure("internal_error", `${method}: no envelope`);
	if (result.ok && SCHEMA_METHODS.includes(method) && result.data?.schema !== 2)
		return failure("page_updated", `${method}: schema ${result.data?.schema}`);
	if (!result.ok && result.code === "ledger_scope") return failure("ledger_scope");
	return result;
}

function statusFailure(method, status) {
	if (status === 401 || status === 403) return failure("forbidden", `${method}: HTTP ${status}`);
	if (status === 429) return failure("rate_limited", `${method}: HTTP 429`);
	return failure("internal_error", `${method}: HTTP ${status}`);
}

function failure(code, detail, { reportError = true } = {}) {
	if (reportError && !EXPECTED.includes(code)) {
		report({ error_code: code, error_class: "PaymentCalendarV2Client", message: detail });
	}
	return { ok: false, code, ...FAILURES[code] };
}

function listArgs({ company, kind, side, view, date, ym, bucket, sort, order }) {
	return {
		company,
		kind: allowed(LIST_KINDS, kind),
		side: allowed(SIDES, side),
		view: ["day", "month"].includes(kind) ? allowed(VIEWS, view) : undefined,
		date: kind === "day" ? date : undefined,
		ym: kind === "month" ? ym : undefined,
		bucket: kind === "open_bucket" ? allowed(BUCKETS, bucket) : undefined,
		sort: allowed(SORT_FIELDS, sort),
		order: allowed(SORT_ORDERS, order),
	};
}

function allowed(values, value) {
	return values.includes(value) ? value : undefined;
}

function pageSize(value, max = 100) {
	return Number.isInteger(value) && value >= 1 && value <= max ? value : undefined;
}
