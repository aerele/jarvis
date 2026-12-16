import { ref } from "vue";
import { exportList, getExportStatus } from "@/api/paymentCalendarV2";
import { report } from "@/lib/errorReporter";
import { __ } from "@/lib/i18n";
import { exportErrorText } from "./listCopy.js";

const MINUTE = 60000;
const EXPORT_LIMIT = 30 * MINUTE;

// showToast(text, url, code): the code is the error reference of a failure toast.
export function useListExport(router, showToast, onRefused) {
	const exporting = ref(false);
	let stopPoll;
	let closed = false;
	return { exporting, run, stop };

	function stop() {
		closed = true;
		stopPoll?.();
	}

	function failed(code, side, cause) {
		showToast(exportErrorText(code, side, cause), null, code);
	}

	function refused(code, side, cause) {
		failed(code, side, cause);
		if (!closed && code === "ledger_scope") onRefused(code);
	}

	async function run(args) {
		if (exporting.value || closed) return;
		const { side } = args;
		exporting.value = true;
		try {
			const result = await exportList(args);
			if (!result.ok) {
				refused(result.code, side, result.cause);
				return;
			}
			const data = result.data;
			if (data.mode === "file") {
				// The file is the answer to the click, so it saves even when the page has changed.
				downloadCsv(data);
				showToast(
					data.filename ? __("Exported to {0}", [data.filename]) : __("CSV downloaded.")
				);
			} else if (data.mode === "background") {
				showToast(exportQueuedText(data.notify?.email));
				if (closed) return;
				stopPoll?.();
				stopPoll = pollExport(data.export_id, {
					router,
					onComplete: finished,
					onError: (code, cause) => failed(code, side, cause),
					onRefused: (code, cause) => refused(code, side, cause),
					onTimeout: () =>
						showToast(
							__("The export is taking long. Check your Jarvis notifications.")
						),
				});
			} else {
				report({
					error_code: "internal_error",
					error_class: "PaymentCalendarExport",
					message: "export_list: unknown mode",
				});
				showToast(exportErrorText("internal_error"), null, "internal_error");
			}
		} finally {
			exporting.value = false;
		}
	}

	function finished(status) {
		const url = privateExportUrl(status.file_url);
		showToast(
			url
				? __("Export ready.")
				: __("Export ready. Open your Jarvis notifications for the file."),
			url
		);
	}
}

// O28-2: the Jarvis notification is always sent; the email only when `notify.email` is true.
function exportQueuedText(email) {
	return email
		? __(
				"Large export: we will email you a download link when it is ready (also in your notifications)."
		  )
		: __(
				"Large export: you will get a Jarvis notification with the download link when it is ready."
		  );
}

function downloadCsv({ blob, filename }) {
	const url = URL.createObjectURL(blob);
	const anchor = document.createElement("a");
	anchor.href = url;
	anchor.download = filename || "payment-calendar.csv";
	document.body.appendChild(anchor);
	try {
		anchor.click();
	} finally {
		anchor.remove();
		setTimeout(() => URL.revokeObjectURL(url), 10000);
	}
}

// The dialog and route can stop the poll while the background export runs.
export function pollExport(
	exportId,
	{ router, onComplete, onError, onRefused = onError, onTimeout }
) {
	const started = Date.now();
	const route = router?.currentRoute.value.path;
	const removeHook = router?.afterEach((to) => {
		if (to.path !== route) stop();
	});
	let timer;
	let stopped = false;
	window.addEventListener("pagehide", stop);
	schedule();
	return stop;

	function stop() {
		if (stopped) return;
		stopped = true;
		clearTimeout(timer);
		removeHook?.();
		window.removeEventListener("pagehide", stop);
	}

	function expire() {
		stop();
		onTimeout?.();
	}

	function schedule() {
		const elapsed = Date.now() - started;
		const remaining = EXPORT_LIMIT - elapsed;
		if (remaining <= 0) return expire();
		timer = setTimeout(poll, Math.min(remaining, elapsed < MINUTE ? 5000 : 15000));
	}

	async function poll() {
		if (Date.now() - started >= EXPORT_LIMIT) return expire();
		const result = await getExportStatus({ export_id: exportId });
		if (stopped) return;
		if (result.ok && result.data.state === "complete") {
			stop();
			onComplete(result.data);
		} else if (result.ok && result.data.state === "failed") {
			stop();
			onError(result.data.code, result.data.cause);
		} else if (!result.ok && !result.retryable) {
			stop();
			onRefused(result.code, result.cause);
		} else {
			schedule();
		}
	}
}

export function privateExportUrl(url) {
	if (typeof url !== "string" || !url.startsWith("/private/files/")) return null;
	const parsed = new URL(url, window.location.origin);
	return parsed.origin === window.location.origin &&
		parsed.pathname.startsWith("/private/files/")
		? parsed.href
		: null;
}
