import { report } from "@/lib/errorReporter";
import {
	createJobTracker,
	isJobState,
	refreshDelay,
	retryDelay,
	safeError,
	STALL_ERROR,
} from "@/lib/paymentCalendar/polling";

// Reads one method until its answer settles (contract section 7).
// receive(data, issue) gets every answer. A failed refresh that the screen can survive comes as
// receive(null, issue, true): `holdsData()` says figures are on the screen, so they stay, and the
// read comes again after 15 s, 30 s and 60 s. After that the read stops until the user asks again.
// `isJob(data)` says an answer is a job that is still running (a list also polls open_state "preparing").
export function pollPaymentCalendar(
	read,
	receive,
	current,
	{ holdsData = () => false, isJob = isJobState } = {}
) {
	const tracker = createJobTracker();
	let timer;
	let disposed = false;
	let reading = false;
	let waiting = false;
	let failures = 0;

	document.addEventListener("visibilitychange", onVisible);
	void run(true);
	return () => {
		disposed = true;
		clearTimeout(timer);
		document.removeEventListener("visibilitychange", onVisible);
	};

	async function run(first = false) {
		waiting = false;
		reading = true;
		let result;
		try {
			result = await read(first);
		} catch (error) {
			report({
				error_code: "internal_error",
				error_class: "PaymentCalendarRead",
				message: `read failed: ${error?.name}`,
			});
		}
		reading = false;
		if (disposed || !current()) return;
		if (!result?.ok) return fail(safeError(result));

		failures = 0;
		const data = result.data;
		if (isJob(data)) {
			const step = tracker.next(data);
			if (step.stall && !step.delay) return stall();
			wait(step.stall ? stall : run, step.delay, !step.stall);
		} else {
			tracker.reset();
			if (data.state === "refreshing") wait(run, refreshDelay(data), true);
		}
		receive(data, null);
	}

	function fail(issue) {
		if (!issue.retryable || !holdsData()) return receive(null, issue);
		const delay = retryDelay(failures++);
		if (delay != null) wait(run, delay, true);
		receive(null, issue, true);
	}

	function stall() {
		if (disposed || !current()) return;
		report({
			error_code: STALL_ERROR.code,
			error_class: "PaymentCalendarStall",
			message: "a job showed no progress",
		});
		receive(null, STALL_ERROR);
	}

	// A resumable wait ends early when the tab comes back, so a figure does not stay old for a minute.
	function wait(next, delay, resumable) {
		timer = setTimeout(next, delay);
		waiting = resumable;
	}

	function onVisible() {
		if (document.hidden || disposed || reading || !waiting) return;
		clearTimeout(timer);
		void run();
	}
}
