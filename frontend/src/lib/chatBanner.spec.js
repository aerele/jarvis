import { describe, expect, it } from "vitest";
import { BANNER_ORDER, billingBannerKey, pickBanner } from "./chatBanner";
import { failStreak } from "./failStreak";
import { TOAST_FADE_MS, toastLifetime, toastRole } from "./toastLifetime";

describe("pickBanner", () => {
	// Break: a heads-up outranks a can't-run banner, or two show at once.
	it("the most serious wins: can't run before every heads-up", () => {
		expect(pickBanner({ workersWarn: true, noAi: true })).toEqual({
			key: "noAi",
			blocks: true,
		});
		expect(pickBanner({ subscriptionExpired: true, container: true }).key).toBe("container");
		expect(pickBanner({ notReady: true, workersWarn: true }).blocks).toBe(false);
	});
	// Break: offline is outranked by a stale server banner.
	it("offline leads", () => {
		expect(pickBanner(Object.fromEntries(BANNER_ORDER.map(([k]) => [k, true]))).key).toBe(
			"offline"
		);
	});
	it("returns null when nothing wants the slot", () => {
		expect(pickBanner({})).toBeNull();
	});
	// Break: the red tier and the grey tier are no longer split, so the box greys out for a heads-up.
	it("lists every can't-run key before every heads-up key", () => {
		const flags = BANNER_ORDER.map(([, b]) => b);
		expect(flags.indexOf(false)).toBeGreaterThan(flags.lastIndexOf(true));
	});
	// Break: an overdue plan nudge greys out the box, or an expired plan does not.
	it("only the expired billing phase blocks", () => {
		expect(billingBannerKey({ phase: "expired" })).toBe("billingBlock");
		expect(billingBannerKey({ phase: "grace" })).toBe("billingNote");
		expect(billingBannerKey(null)).toBe("");
	});
});

describe("toastLifetime", () => {
	// Break: an error with an action fades before it can be used, or a plain toast sticks.
	it("plain toasts fade after 5 s, an error with an action stays", () => {
		expect(toastLifetime({ type: "success" })).toBe(5000);
		expect(TOAST_FADE_MS).toBe(5000);
		expect(toastLifetime({ type: "error" })).toBe(5000);
		expect(toastLifetime({ type: "error", action: { label: "Try again" } })).toBe(0);
		expect(toastLifetime({ type: "info", duration: 9000 })).toBe(9000);
	});
	it("errors are alerts, the rest are status", () => {
		expect(toastRole("error")).toBe("alert");
		expect(toastRole("info")).toBe("status");
		expect(toastRole("success")).toBe("status");
	});
});

describe("failStreak", () => {
	const fail = (r) => r.role === "assistant" && !!r.error;
	const u = { role: "user" };
	const bad = { role: "assistant", error: "x" };
	const ok = { role: "assistant" };
	// Break: the streak counts replies from an earlier, answered question.
	it("counts failed replies back to the question, not past it", () => {
		expect(failStreak([ok, u, bad, bad, bad], 4, fail)).toBe(3);
		expect(failStreak([bad, ok, u, bad], 3, fail)).toBe(1);
		expect(failStreak([u, bad, ok, bad], 3, fail)).toBe(1);
	});
});
