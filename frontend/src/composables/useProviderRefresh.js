import { onActivated, onDeactivated, onUnmounted, watch } from "vue";

// Maximum single setTimeout delay (24 hours) to stay safely under the 32-bit signed
// browser timeout limit (~24.8 days), re-arming if a weekly/monthly reset is further out.
const MAX_TIMER_MS = 24 * 60 * 60 * 1000;
const RESET_BUFFER_MS = 1500;
const DEFAULT_SUBSCRIPTION_MAX_AGE_MS = 300000;
const DEFAULT_BALANCE_MAX_AGE_MS = 180000;
const MIN_RETRIGGER_GAP_MS = 10000;
const MIN_RETRY_DELAY_MS = 5000;

/**
 * Shared single-timer scheduler for provider subscription utilization freshness,
 * subscription window resets, live API credit freshness deadlines, and bounded
 * transient failure recovery.
 *
 * Pauses while hidden or deactivated, recalculates and restarts scheduling on
 * activation and tab visibility return, avoids duplicate concurrent requests,
 * and cleans up on unmount.
 */
export function useProviderRefresh({
	getProviders,
	getSubscriptionMaxAgeMs = () => DEFAULT_SUBSCRIPTION_MAX_AGE_MS,
	getSubscriptionReceivedAt = () => 0,
	getBalances = () => [],
	getBalanceUpdatedAt = () => null,
	getBalanceMaxAgeMs = () => DEFAULT_BALANCE_MAX_AGE_MS,
	getBalanceRetryDeadlineMs = () => null,
	getBalanceRetriesUsedUp = () => false,
	isActive,
	isSubscriptionBusy = () => false,
	isBalanceBusy = () => false,
	onSubscriptionRefresh = null,
	onResetRefresh = null,
	onBalanceRefresh = null,
	onVisibleRefresh = null,
	onExpire = null,
}) {
	let timerId = null;
	let lastAutoSubAt = 0;
	let lastAutoSubStamp = 0;
	let lastAutoBalanceAt = 0;
	let lastAutoBalanceStamp = 0;
	let disposed = false;

	function clearTimer() {
		if (timerId !== null) {
			clearTimeout(timerId);
			timerId = null;
		}
	}

	function subscriptionRefreshFn() {
		return typeof onSubscriptionRefresh === "function"
			? onSubscriptionRefresh
			: typeof onResetRefresh === "function"
			? onResetRefresh
			: null;
	}

	function effectiveSubscriptionMaxAgeMs() {
		const raw = Number(getSubscriptionMaxAgeMs?.());
		return Number.isFinite(raw) && raw >= MIN_RETRIGGER_GAP_MS
			? raw
			: DEFAULT_SUBSCRIPTION_MAX_AGE_MS;
	}

	function effectiveBalanceMaxAgeMs() {
		const raw = Number(getBalanceMaxAgeMs?.());
		return Number.isFinite(raw) && raw >= MIN_RETRIGGER_GAP_MS
			? raw
			: DEFAULT_BALANCE_MAX_AGE_MS;
	}

	function parseMs(raw) {
		if (!raw) return null;
		if (typeof raw === "number") {
			return Number.isFinite(raw) && raw > 0 ? raw : null;
		}
		const ts = Date.parse(raw);
		return Number.isFinite(ts) && ts > 0 ? ts : null;
	}

	function collectSubscriptionUpdatedStamps() {
		const providers = getProviders?.() || [];
		if (!Array.isArray(providers) || providers.length === 0) return [];
		const stamps = [];
		for (const prov of providers) {
			if (!prov || typeof prov !== "object") continue;
			const ts = parseMs(prov.updatedAt);
			if (ts !== null) stamps.push(ts);
			const windows = Array.isArray(prov.normalizedWindows)
				? prov.normalizedWindows
				: Object.values(prov.windows || {});
			for (const w of windows) {
				if (!w || typeof w !== "object") continue;
				const wts = parseMs(w.updatedAt);
				if (wts !== null) stamps.push(wts);
			}
		}
		if (stamps.length === 0) {
			const fallback = parseMs(getSubscriptionReceivedAt?.());
			if (fallback !== null) stamps.push(fallback);
		}
		return stamps;
	}

	function nearestSubscriptionDeadlineMs(nowMs = Date.now()) {
		const providers = getProviders?.() || [];
		if (!Array.isArray(providers) || providers.length === 0) return null;
		const defaultMaxAge = effectiveSubscriptionMaxAgeMs();
		const fallbackReceived = parseMs(getSubscriptionReceivedAt?.());
		let nearest = null;

		const consider = (deadline) => {
			if (deadline === null || !Number.isFinite(deadline)) return;
			if (nearest === null || deadline < nearest) nearest = deadline;
		};

		for (const prov of providers) {
			if (!prov || typeof prov !== "object") continue;
			const ttlSec = Number(prov.cacheTtlSeconds);
			const rowMaxAge =
				Number.isFinite(ttlSec) && ttlSec * 1000 >= MIN_RETRIGGER_GAP_MS
					? ttlSec * 1000
					: defaultMaxAge;
			const provUpdatedTs = parseMs(prov.updatedAt) ?? fallbackReceived;
			const provFreshUntil = parseMs(prov.freshUntil);

			let rowFreshDeadline = null;
			if (provFreshUntil !== null) {
				rowFreshDeadline = provFreshUntil;
			} else if (provUpdatedTs !== null) {
				rowFreshDeadline = provUpdatedTs + rowMaxAge;
			}
			if (rowFreshDeadline !== null) {
				const stamp = provUpdatedTs ?? 0;
				if (lastAutoSubAt > 0 && stamp > 0 && stamp <= lastAutoSubStamp) {
					rowFreshDeadline = Math.max(rowFreshDeadline, lastAutoSubAt + rowMaxAge);
				} else if (rowFreshDeadline <= nowMs) {
					rowFreshDeadline = Math.max(
						nowMs + 1000,
						lastAutoSubAt + MIN_RETRIGGER_GAP_MS
					);
				}
				consider(rowFreshDeadline);
			}

			const windows = Array.isArray(prov.normalizedWindows)
				? prov.normalizedWindows
				: Object.values(prov.windows || {});
			for (const w of windows) {
				if (!w || typeof w !== "object") continue;
				const resetTs = parseMs(w.resetsAt || w.resets_at);
				if (resetTs !== null) {
					if (resetTs > nowMs) {
						consider(resetTs + RESET_BUFFER_MS);
					} else {
						consider(Math.max(nowMs + 1000, lastAutoSubAt + MIN_RETRIGGER_GAP_MS));
					}
				}
				const wUpdated = parseMs(w.updatedAt);
				const wFreshUntil = parseMs(w.freshUntil);
				let wDeadline =
					wFreshUntil !== null
						? wFreshUntil
						: wUpdated !== null
						? wUpdated + rowMaxAge
						: null;
				if (wDeadline !== null) {
					const stamp = wUpdated ?? provUpdatedTs ?? 0;
					if (lastAutoSubAt > 0 && stamp > 0 && stamp <= lastAutoSubStamp) {
						wDeadline = Math.max(wDeadline, lastAutoSubAt + rowMaxAge);
					} else if (wDeadline <= nowMs) {
						wDeadline = Math.max(nowMs + 1000, lastAutoSubAt + MIN_RETRIGGER_GAP_MS);
					}
					consider(wDeadline);
				}
			}
		}
		return nearest;
	}

	function collectBalanceUpdatedTimestamps() {
		const balances = getBalances?.() || [];
		if (!Array.isArray(balances) || balances.length === 0) return [];
		const stamps = [];
		for (const row of balances) {
			if (!row || typeof row !== "object") continue;
			if (!shouldScheduleRow(row)) continue;
			const ts = parseMs(row.updatedAt);
			if (ts !== null) stamps.push(ts);
		}
		if (stamps.length === 0) {
			const hasScheduleable = balances.some(
				(r) => r && typeof r === "object" && shouldScheduleRow(r)
			);
			if (hasScheduleable) {
				const fallback = parseMs(getBalanceUpdatedAt?.());
				if (fallback !== null) stamps.push(fallback);
			}
		}
		return stamps;
	}

	function shouldScheduleRow(row) {
		const status = row?.status;
		if (status === "unsupported") return false;
		// Completely unauthorized keys (no spending limit or balance) are not retried automatically
		// until credentials change or the user refreshes manually.
		if (
			status === "not_authorized" &&
			!row.retryable &&
			!row.balance &&
			!(Array.isArray(row.balances) && row.balances.length) &&
			!row.spendingLimit
		) {
			return false;
		}
		return true;
	}

	// A failed balance row asks for another read, unless the caller's retry limit is used up.
	// After that only a manual refresh or changed credentials read it again.
	function isRetryableRow(row) {
		return (
			Boolean(row.retryable) ||
			row.status === "temporarily_unavailable" ||
			row.status === "rate_limited" ||
			row.status === "partial"
		);
	}

	function nearestBalanceDeadlineMs(nowMs = Date.now()) {
		const maxAge = effectiveBalanceMaxAgeMs();
		let nearest = null;
		const consider = (deadline) => {
			if (deadline === null || !Number.isFinite(deadline)) return;
			if (nearest === null || deadline < nearest) nearest = deadline;
		};

		const explicitRetry = Number(getBalanceRetryDeadlineMs?.());
		if (Number.isFinite(explicitRetry) && explicitRetry > 0) {
			const guarded =
				lastAutoBalanceAt > 0
					? Math.max(explicitRetry, lastAutoBalanceAt + MIN_RETRY_DELAY_MS)
					: explicitRetry;
			consider(guarded);
		}

		const balances = getBalances?.() || [];
		const fallbackUpdated = parseMs(getBalanceUpdatedAt?.());
		for (const row of balances) {
			if (!row || typeof row !== "object" || !shouldScheduleRow(row)) continue;
			const ts = parseMs(row.updatedAt) ?? fallbackUpdated;
			if (isRetryableRow(row)) {
				if (getBalanceRetriesUsedUp()) continue;
				const retrySecs = Number(row.retryAfterSeconds);
				const retryDelay =
					Number.isFinite(retrySecs) && retrySecs > 0
						? Math.max(MIN_RETRY_DELAY_MS, retrySecs * 1000)
						: Math.min(maxAge, 60000);
				let deadline = ts !== null ? ts + retryDelay : nowMs + retryDelay;
				if (lastAutoBalanceAt > 0 && ts !== null && ts <= lastAutoBalanceStamp) {
					deadline = Math.max(deadline, lastAutoBalanceAt + retryDelay);
				} else if (deadline <= nowMs) {
					deadline = Math.max(nowMs + 1000, lastAutoBalanceAt + MIN_RETRY_DELAY_MS);
				}
				consider(deadline);
				continue;
			}
			if (ts === null) continue;
			let deadline = ts + maxAge;
			if (lastAutoBalanceAt > 0 && ts <= lastAutoBalanceStamp) {
				deadline = Math.max(deadline, lastAutoBalanceAt + maxAge);
			} else if (deadline <= nowMs) {
				deadline = Math.max(nowMs + 1000, lastAutoBalanceAt + MIN_RETRIGGER_GAP_MS);
			}
			consider(deadline);
		}
		return nearest;
	}

	function hasExpiredWindow(nowMs = Date.now()) {
		for (const prov of getProviders?.() || []) {
			if (!prov || typeof prov !== "object") continue;
			const windows = Array.isArray(prov.normalizedWindows)
				? prov.normalizedWindows
				: Object.values(prov.windows || {});
			for (const w of windows) {
				if (!w || typeof w !== "object") continue;
				const ts = parseMs(w.resetsAt || w.resets_at);
				if (ts !== null && ts <= nowMs) return true;
			}
		}
		return false;
	}

	function hasStaleSubscription(nowMs = Date.now()) {
		const providers = getProviders?.() || [];
		if (!Array.isArray(providers) || providers.length === 0) return false;
		const defaultMaxAge = effectiveSubscriptionMaxAgeMs();
		const fallbackReceived = parseMs(getSubscriptionReceivedAt?.());
		for (const prov of providers) {
			if (!prov || typeof prov !== "object") continue;
			const ttlSec = Number(prov.cacheTtlSeconds);
			const rowMaxAge =
				Number.isFinite(ttlSec) && ttlSec * 1000 >= MIN_RETRIGGER_GAP_MS
					? ttlSec * 1000
					: defaultMaxAge;
			const freshUntil = parseMs(prov.freshUntil);
			if (freshUntil !== null && freshUntil <= nowMs) return true;
			const ts = parseMs(prov.updatedAt) ?? fallbackReceived;
			if (ts !== null && ts + rowMaxAge <= nowMs) return true;
		}
		return false;
	}

	function hasStaleOrDueBalance(nowMs = Date.now()) {
		const explicitRetry = Number(getBalanceRetryDeadlineMs?.());
		if (Number.isFinite(explicitRetry) && explicitRetry > 0 && explicitRetry <= nowMs) {
			return true;
		}
		const maxAge = effectiveBalanceMaxAgeMs();
		const fallbackUpdated = parseMs(getBalanceUpdatedAt?.());
		for (const row of getBalances?.() || []) {
			if (!row || typeof row !== "object" || !shouldScheduleRow(row)) continue;
			const ts = parseMs(row.updatedAt) ?? fallbackUpdated;
			if (isRetryableRow(row)) {
				if (getBalanceRetriesUsedUp()) continue;
				const retrySecs = Number(row.retryAfterSeconds);
				const retryDelay =
					Number.isFinite(retrySecs) && retrySecs > 0
						? Math.max(MIN_RETRY_DELAY_MS, retrySecs * 1000)
						: Math.min(maxAge, 60000);
				if (ts === null || ts + retryDelay <= nowMs) return true;
			} else if (ts !== null && ts + maxAge <= nowMs) {
				return true;
			}
		}
		return false;
	}

	function scheduleNext() {
		clearTimer();
		if (disposed || !isActive()) return;
		if (typeof document !== "undefined" && document.hidden) return;

		const nowMs = Date.now();
		const subFn = subscriptionRefreshFn();
		const subTarget = subFn ? nearestSubscriptionDeadlineMs(nowMs) : null;
		const balanceTarget =
			typeof onBalanceRefresh === "function" ? nearestBalanceDeadlineMs(nowMs) : null;

		let target = subTarget;
		if (balanceTarget !== null && (target === null || balanceTarget < target)) {
			target = balanceTarget;
		}
		if (target === null) return;

		const rawDelay = target - nowMs;
		const isRetryTarget =
			balanceTarget !== null &&
			balanceTarget === target &&
			Number.isFinite(Number(getBalanceRetryDeadlineMs?.()));
		const minFloor = isRetryTarget ? MIN_RETRY_DELAY_MS : 1000;
		const lastTrigger = Math.max(lastAutoSubAt, lastAutoBalanceAt);
		const sinceLast = nowMs - lastTrigger;
		const guardFloor =
			!isRetryTarget && sinceLast < MIN_RETRIGGER_GAP_MS ? MIN_RETRIGGER_GAP_MS : minFloor;
		const delay = Math.min(MAX_TIMER_MS, Math.max(rawDelay, guardFloor));

		timerId = setTimeout(() => {
			timerId = null;
			if (disposed || !isActive()) return;
			if (typeof document !== "undefined" && document.hidden) return;
			const firedAt = Date.now();
			onExpire?.(firedAt);
			if (target > firedAt) {
				// Long delay chunk (>24 hours) completed; re-arm remaining time.
				scheduleNext();
				return;
			}

			const subDue =
				subFn !== null &&
				subTarget !== null &&
				subTarget <= firedAt &&
				!isSubscriptionBusy();
			const balanceDue =
				typeof onBalanceRefresh === "function" &&
				balanceTarget !== null &&
				balanceTarget <= firedAt &&
				!isBalanceBusy();

			const tasks = [];
			if (subDue) {
				const stamps = collectSubscriptionUpdatedStamps();
				lastAutoSubAt = firedAt;
				lastAutoSubStamp = stamps.length ? Math.max(...stamps) : lastAutoSubStamp;
				tasks.push(Promise.resolve(subFn()));
			}
			if (balanceDue) {
				const stamps = collectBalanceUpdatedTimestamps();
				lastAutoBalanceAt = firedAt;
				lastAutoBalanceStamp = stamps.length ? Math.max(...stamps) : lastAutoBalanceStamp;
				tasks.push(Promise.resolve(onBalanceRefresh()));
			}
			if (tasks.length === 0) {
				scheduleNext();
				return;
			}
			Promise.allSettled(tasks).finally(() => {
				if (!disposed && isActive()) scheduleNext();
			});
		}, delay);
	}

	function syncOnResume() {
		if (disposed || !isActive()) return;
		if (typeof document !== "undefined" && document.hidden) {
			clearTimer();
			return;
		}
		const nowMs = Date.now();
		const subFn = subscriptionRefreshFn();
		const expiredBeforeStrip = hasExpiredWindow(nowMs);
		const staleBeforeStrip = hasStaleSubscription(nowMs);
		onExpire?.(nowMs);
		const subDue =
			subFn !== null &&
			(expiredBeforeStrip || staleBeforeStrip) &&
			nowMs - lastAutoSubAt >= MIN_RETRIGGER_GAP_MS &&
			!isSubscriptionBusy();
		const balanceDue =
			typeof onBalanceRefresh === "function" &&
			hasStaleOrDueBalance(nowMs) &&
			nowMs - lastAutoBalanceAt >= MIN_RETRY_DELAY_MS &&
			!isBalanceBusy();

		if (!subDue && !balanceDue) {
			scheduleNext();
			return;
		}

		const tasks = [];
		if (subDue) {
			const stamps = collectSubscriptionUpdatedStamps();
			lastAutoSubAt = nowMs;
			lastAutoSubStamp = stamps.length ? Math.max(...stamps) : lastAutoSubStamp;
			tasks.push(
				Promise.resolve(
					typeof onVisibleRefresh === "function" && !balanceDue
						? onVisibleRefresh()
						: subFn()
				)
			);
		}
		if (balanceDue) {
			const stamps = collectBalanceUpdatedTimestamps();
			lastAutoBalanceAt = nowMs;
			lastAutoBalanceStamp = stamps.length ? Math.max(...stamps) : lastAutoBalanceStamp;
			tasks.push(Promise.resolve(onBalanceRefresh()));
		}
		if (tasks.length === 0) {
			scheduleNext();
			return;
		}
		Promise.allSettled(tasks).finally(() => {
			if (!disposed && isActive()) scheduleNext();
		});
	}

	function resetAutoTracking() {
		lastAutoSubAt = 0;
		lastAutoSubStamp = 0;
		lastAutoBalanceAt = 0;
		lastAutoBalanceStamp = 0;
	}

	if (typeof document !== "undefined") {
		document.addEventListener("visibilitychange", syncOnResume);
	}

	watch(
		() => [
			getProviders?.(),
			getBalances?.(),
			getBalanceUpdatedAt?.(),
			getBalanceRetryDeadlineMs?.(),
		],
		() => {
			scheduleNext();
		},
		{ deep: true }
	);

	onActivated(() => {
		syncOnResume();
	});

	onDeactivated(() => {
		clearTimer();
	});

	onUnmounted(() => {
		disposed = true;
		clearTimer();
		if (typeof document !== "undefined") {
			document.removeEventListener("visibilitychange", syncOnResume);
		}
	});

	return {
		scheduleNext,
		clearTimer,
		resetAutoTracking,
	};
}
