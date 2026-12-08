import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { USER_DEFAULT } from "@/lib/dashboardFilterDefaults";

vi.mock("@/api/dashboards", () => ({ resolveFilterDefaults: vi.fn() }));
import { useFilterSnapshot } from "./useFilterSnapshot";

const company = {
	fieldname: "company",
	label: "Company",
	fieldtype: "Link",
	options: "Company",
	default: USER_DEFAULT,
	reqd: 1,
};
const item = {
	fieldname: "item",
	label: "Item",
	fieldtype: "Link",
	options: "Item",
	default: "",
	reqd: 0,
};
const ok = (value) => ({ status: "ok", value });

// A resolve() whose replies the test settles by hand.
function gate() {
	const calls = [];
	const resolve = vi.fn((rows) => new Promise((res, rej) => calls.push({ rows, res, rej })));
	return { calls, resolve };
}
const tick = () => vi.advanceTimersByTimeAsync(0);

let g;
let snap;
beforeEach(() => {
	vi.useFakeTimers();
	g = gate();
	snap = useFilterSnapshot({ resolve: g.resolve, timeoutMs: 10000 });
});
afterEach(() => {
	snap.cancel();
	vi.useRealTimers();
});

describe("a token default is held until the lookup settles", () => {
	it("keeps the value empty, never exposes the token, and sends only the token rows", async () => {
		snap.init([company, item], { key: "K" });

		expect(snap.values.value).toEqual({ company: "", item: "" });
		expect(snap.applied.value).toEqual({ company: "", item: "" });
		expect(snap.settledKey.value).toBe("");
		expect(g.calls).toHaveLength(1);
		expect(g.calls[0].rows).toEqual([company]);
	});

	it("applies the resolved value to the bar and the canvas together, then marks the key settled", async () => {
		snap.init([company], { key: "K" });
		g.calls[0].res({ company: ok("ACME") });
		await tick();

		expect(snap.values.value).toEqual({ company: "ACME" });
		expect(snap.applied.value).toEqual({ company: "ACME" });
		expect(snap.settledKey.value).toBe("K");
		expect(snap.failed.value).toEqual({});
	});

	it("treats an ok reply with an empty value as no default", async () => {
		snap.init([company], { key: "K" });
		g.calls[0].res({ company: ok("") });
		await tick();
		expect(snap.values.value).toEqual({ company: "" });
		expect(snap.failed.value).toEqual({});
		expect(snap.settledKey.value).toBe("K");
	});

	it("settles at once and calls nothing when no def needs a lookup", () => {
		snap.init([{ ...item, default: "X" }], { key: "K" });
		expect(snap.values.value).toEqual({ item: "X" });
		expect(snap.settledKey.value).toBe("K");
		expect(g.resolve).not.toHaveBeenCalled();
	});
});

describe("late replies", () => {
	it("keeps a value the user picked during the wait", async () => {
		snap.init([company], { key: "K" });
		snap.onChange({ company: "PICKED" });
		g.calls[0].res({ company: ok("ACME") });
		await tick();

		expect(snap.values.value).toEqual({ company: "PICKED" });
		expect(snap.applied.value).toEqual({ company: "PICKED" });
		expect(snap.settledKey.value).toBe("K");
	});

	it("keeps a user pick on another field and still applies the resolved one", async () => {
		snap.init([company, item], { key: "K" });
		snap.onChange({ company: "", item: "I-1" });
		g.calls[0].res({ company: ok("ACME") });
		await tick();
		expect(snap.applied.value).toEqual({ company: "ACME", item: "I-1" });
	});

	it("drops the reply of a superseded filter set", async () => {
		snap.init([company], { key: "A" });
		snap.init([{ ...company, options: "Other" }], { key: "B" });
		g.calls[0].res({ company: ok("OLD") });
		await tick();
		expect(snap.values.value).toEqual({ company: "" });
		expect(snap.settledKey.value).toBe("");

		g.calls[1].res({ company: ok("NEW") });
		await tick();
		expect(snap.values.value).toEqual({ company: "NEW" });
		expect(snap.settledKey.value).toBe("B");
	});

	it("drops the reply after reset", async () => {
		snap.init([company], { key: "A" });
		snap.reset();
		g.calls[0].res({ company: ok("OLD") });
		await tick();
		expect(snap.values.value).toEqual({});
		expect(snap.settledKey.value).toBe("");
	});

	it("flushes a pending debounced pick without letting it overwrite the resolved value", async () => {
		const applyHook = vi.fn();
		snap = useFilterSnapshot({ resolve: g.resolve, onApply: applyHook });
		snap.init([company, item], { key: "K" });
		snap.onChange({ company: "", item: "I-1" });
		g.calls[0].res({ company: ok("ACME") });
		await tick();
		await vi.advanceTimersByTimeAsync(1000);
		expect(snap.applied.value).toEqual({ company: "ACME", item: "I-1" });
		expect(applyHook).toHaveBeenCalledTimes(1);
	});
});

describe("a failed lookup", () => {
	it.each([
		["a failed status", () => g.calls[0].res({ company: { status: "failed" } })],
		["an error envelope", () => g.calls[0].res({ ok: false, error: { code: "X" } })],
		["a rejected call", () => g.calls[0].rej(new Error("net"))],
	])("flags the field and leaves it empty on %s", async (_n, fail) => {
		snap.init([company], { key: "K" });
		fail();
		await tick();

		expect(snap.failed.value).toEqual({ company: true });
		expect(snap.values.value).toEqual({ company: "" });
		expect(snap.settledKey.value).toBe("K");
	});

	it("fails after the timeout and ignores the reply that arrives later", async () => {
		snap.init([company], { key: "K" });
		await vi.advanceTimersByTimeAsync(10000);
		expect(snap.failed.value).toEqual({ company: true });

		g.calls[0].res({ company: ok("LATE") });
		await tick();
		expect(snap.values.value).toEqual({ company: "" });
	});

	it("keeps a saved view's failed default and builds its retry row", () => {
		snap.init([{ ...company, default: "", default_status: "failed" }], { key: "K" });
		expect(snap.failed.value).toEqual({ company: true });
		expect(snap.settledKey.value).toBe("K");
		expect(g.resolve).not.toHaveBeenCalled();
	});

	it("retry sends the failed rows, applies the value and clears the flag", async () => {
		snap.init([company], { key: "K" });
		g.calls[0].res({ company: { status: "failed" } });
		await tick();

		const done = snap.retry();
		expect(snap.retrying.value).toBe(true);
		expect(g.calls[1].rows).toEqual([company]);
		g.calls[1].res({ company: ok("ACME") });
		await done;

		expect(snap.retrying.value).toBe(false);
		expect(snap.failed.value).toEqual({});
		expect(snap.applied.value).toEqual({ company: "ACME" });
	});

	it("retry that fails again keeps the flag", async () => {
		snap.init([company], { key: "K" });
		g.calls[0].res({ company: { status: "failed" } });
		await tick();
		const done = snap.retry();
		g.calls[1].rej(new Error("net"));
		await done;
		expect(snap.failed.value).toEqual({ company: true });
		expect(snap.retrying.value).toBe(false);
	});

	it("retry keeps a value the user picked while it ran", async () => {
		snap.init([company], { key: "K" });
		g.calls[0].res({ company: { status: "failed" } });
		await tick();
		const done = snap.retry();
		snap.onChange({ company: "PICKED" });
		g.calls[1].res({ company: ok("ACME") });
		await done;
		expect(snap.values.value).toEqual({ company: "PICKED" });
		expect(snap.failed.value).toEqual({});
	});

	it("a pick clears the flag once it is applied", async () => {
		snap.init([company], { key: "K" });
		g.calls[0].res({ company: { status: "failed" } });
		await tick();
		snap.onChange({ company: "PICKED" });
		await vi.advanceTimersByTimeAsync(400);
		expect(snap.failed.value).toEqual({});
		expect(snap.applied.value).toEqual({ company: "PICKED" });
	});

	it("clearDefault drops the flag at once and keeps the value empty", async () => {
		snap.init([company], { key: "K" });
		g.calls[0].res({ company: { status: "failed" } });
		await tick();
		snap.clearDefault("company");
		expect(snap.failed.value).toEqual({});
		expect(snap.applied.value).toEqual({ company: "" });
	});
});

describe("clearDefault with another pick still debouncing", () => {
	it("applies both at once, so the paused sources run with the picked value", async () => {
		snap.init([company, item], { key: "K" });
		g.calls[0].res({ company: { status: "failed" } });
		await tick();
		snap.onChange({ company: "", item: "I-1" });
		snap.clearDefault("company");
		expect(snap.applied.value).toEqual({ company: "", item: "I-1" });
	});
});

describe("retry keeps picks elsewhere", () => {
	it("does not wipe a pick on a field whose first lookup is still pending", async () => {
		snap.init([{ ...company, default: "", default_status: "failed" }, item], {
			key: "K",
			seed: { item: USER_DEFAULT },
		});
		snap.onChange({ company: "", item: "I-1" });
		const done = snap.retry();
		g.calls[1].res({ company: ok("ACME") });
		await done;

		g.calls[0].res({ item: ok("WIDGET") }); // late first-lookup reply
		await tick();
		expect(snap.values.value).toEqual({ company: "ACME", item: "I-1" });
	});

	it("retries a failed field while another field's first lookup is still pending", async () => {
		snap.init([{ ...company, default: "", default_status: "failed" }, item], {
			key: "K",
			seed: { item: USER_DEFAULT },
		});
		expect(snap.settledKey.value).toBe("");
		const done = snap.retry();
		expect(g.calls[1].rows.map((r) => r.fieldname)).toEqual(["company"]);
		g.calls[1].res({ company: ok("ACME") });
		await done;
		expect(snap.values.value).toEqual({ company: "ACME", item: "" });
		expect(snap.settledKey.value).toBe(""); // item is still pending

		g.calls[0].res({ item: ok("WIDGET") });
		await tick();
		expect(snap.values.value).toEqual({ company: "ACME", item: "WIDGET" });
		expect(snap.settledKey.value).toBe("K");
	});
});

describe("cancel (unmount)", () => {
	it("writes no state when a pending lookup replies afterwards", async () => {
		snap.init([company], { key: "K" });
		snap.cancel();
		g.calls[0].res({ company: ok("ACME") });
		await tick();
		expect(snap.values.value).toEqual({ company: "" });
		expect(snap.settledKey.value).toBe("");
		expect(snap.failed.value).toEqual({});
	});

	it("writes no state when a pending retry replies afterwards", async () => {
		snap.init([company], { key: "K" });
		g.calls[0].res({ company: { status: "failed" } });
		await tick();
		const done = snap.retry();
		snap.cancel();
		g.calls[1].res({ company: ok("ACME") });
		await done;
		expect(snap.values.value).toEqual({ company: "" });
		expect(snap.failed.value).toEqual({ company: true });
	});

	it("clears the lookup timeout timer", () => {
		snap.init([company], { key: "K" });
		expect(vi.getTimerCount()).toBeGreaterThan(0);
		snap.cancel();
		expect(vi.getTimerCount()).toBe(0);
	});
});

describe("the token never leaks", () => {
	it("is absent from every exposed value across a full cycle", async () => {
		const seen = [];
		const grab = () => seen.push(JSON.stringify([snap.values.value, snap.applied.value]));
		snap.init([company, item], { key: "K" });
		grab();
		g.calls[0].res({ company: ok("ACME") });
		await tick();
		grab();
		snap.init([company], { key: "K2", seed: { company: USER_DEFAULT } });
		grab();
		expect(seen.join()).not.toContain("$");
	});
});

describe("revising the filter set keeps what is still valid", () => {
	const key = "K2";

	it("leaves out a field whose lookup is still pending, so the next set looks it up itself", () => {
		snap.init([company, item], { key: "K" });
		snap.revise([company, item], { key });
		expect(snap.values.value).toEqual({ company: "", item: "" });
		expect(g.calls).toHaveLength(2);
	});

	it("keeps a pick made during the wait and a resolved value without a new lookup", async () => {
		snap.init([company, item], { key: "K" });
		snap.onChange({ company: "", item: "I-1" });
		g.calls[0].res({ company: ok("ACME") });
		await tick();
		snap.revise([company, item], { key });
		expect(snap.values.value).toEqual({ company: "ACME", item: "I-1" });
		expect(g.calls).toHaveLength(1);
		expect(snap.settledKey.value).toBe(key);
	});

	it("leaves out a failed field until the viewer chooses a value", async () => {
		snap.init([company], { key: "K" });
		g.calls[0].res({ company: { status: "failed" } });
		await tick();
		snap.revise([company], { key });
		expect(g.calls).toHaveLength(2); // looked up again
	});

	it("looks up a field that is newly declared $user_default instead of carrying its old value", async () => {
		const plain = { ...company, default: "" };
		snap.init([plain], { key: "K" });
		snap.revise([company], { key });
		expect(snap.values.value).toEqual({ company: "" });
		expect(snap.settledKey.value).toBe("");
		expect(g.calls).toHaveLength(1);
		g.calls[0].res({ company: ok("ACME") });
		await tick();
		expect(snap.values.value).toEqual({ company: "ACME" });
		expect(snap.settledKey.value).toBe(key);
	});

	it("takes a changed static default instead of the one it carried", () => {
		snap.init([{ ...item, default: "OLD" }], { key: "K" });
		snap.revise([{ ...item, default: "NEW" }], { key });
		expect(snap.values.value).toEqual({ item: "NEW" });
	});

	it("drops a pick when the field now points at another DocType", () => {
		snap.init([item], { key: "K" });
		snap.onChange({ item: "I-1" });
		snap.revise([{ ...item, options: "Supplier", default: "S-DEFAULT" }], { key });
		expect(snap.values.value).toEqual({ item: "S-DEFAULT" });
	});

	it("drops a carried default when the field now points at another DocType", () => {
		snap.init([{ ...item, default: "I-1" }], { key: "K" });
		snap.revise([{ ...item, options: "Supplier", default: "" }], { key });
		expect(snap.values.value).toEqual({ item: "" });
	});

	it("keeps a pick on a field whose default changed, and still counts it as a pick", () => {
		snap.init([item], { key: "K" });
		snap.onChange({ item: "I-1" });
		snap.revise([{ ...item, default: "NEW" }], { key });
		expect(snap.values.value).toEqual({ item: "I-1" });
		snap.revise([{ ...item, default: "NEWER" }], { key: "K3" });
		expect(snap.values.value).toEqual({ item: "I-1" });
	});

	it("keeps a pick when the field switches to $user_default, and asks the server for nothing", () => {
		snap.init([item], { key: "K" });
		snap.onChange({ item: "I-1" });
		snap.revise([{ ...item, default: USER_DEFAULT }], { key });
		expect(snap.values.value).toEqual({ item: "I-1" });
		expect(g.calls).toHaveLength(0);
	});
});

describe("display labels of picked values", () => {
	const acme = { company: { value: "ACME", label: "Acme Limited" } };

	it("keeps the labels the bar reports", () => {
		snap.init([item], { key: "K" });
		expect(snap.labels.value).toEqual({});
		snap.setLabels(acme);
		expect(snap.labels.value).toEqual(acme);
	});

	it("keeps a label across a new filter set only while its value is carried", () => {
		snap.init([company], { key: "K", seed: { company: "ACME" } });
		snap.setLabels(acme);
		snap.init([company, item], { key: "K2", seed: { company: "ACME" } });
		expect(snap.labels.value).toEqual(acme);
		snap.init([company, item], { key: "K3", seed: { company: "OTHER" } });
		expect(snap.labels.value).toEqual({});
	});

	it("clears the labels on reset", () => {
		snap.setLabels(acme);
		snap.reset();
		expect(snap.labels.value).toEqual({});
	});
});

describe("what onApply is told", () => {
	it("names the fields the viewer touched, so a cleared default can outlive the page", async () => {
		const onApply = vi.fn();
		snap = useFilterSnapshot({ resolve: g.resolve, timeoutMs: 10000, onApply });
		snap.init([company, item], { key: "K" });
		g.calls[0].res({ company: { status: "failed" } });
		await tick();
		snap.clearDefault("company");
		expect(onApply).toHaveBeenLastCalledWith({ company: "", item: "" }, new Set(["company"]));

		snap.onChange({ company: "", item: "I-1" });
		await vi.advanceTimersByTimeAsync(400);
		expect(onApply).toHaveBeenLastCalledWith(
			{ company: "", item: "I-1" },
			new Set(["company", "item"])
		);
	});
});

describe("lookup outcome the host can show", () => {
	let warn;
	beforeEach(() => (warn = vi.spyOn(console, "warn").mockImplementation(() => {})));
	afterEach(() => warn.mockRestore());
	const envelope = (message) => ({
		ok: false,
		error: { code: "InvalidArgumentError", message },
	});

	it("tells the host which fields a lookup resolved, not the ones that failed", async () => {
		const onResolved = vi.fn();
		snap = useFilterSnapshot({ resolve: g.resolve, timeoutMs: 10000, onResolved });
		snap.init([company, item], { key: "K", seed: { item: USER_DEFAULT } });
		g.calls[0].res({ company: { status: "failed" }, item: ok("WIDGET") });
		await tick();
		expect(onResolved).toHaveBeenLastCalledWith(["item"]);

		const done = snap.retry();
		g.calls[1].res({ company: ok("ACME") });
		await done;
		expect(onResolved).toHaveBeenLastCalledWith(["company"]);
	});

	it("keeps the server's message for an error envelope, and drops it once resolved", async () => {
		snap.init([company], { key: "K" });
		g.calls[0].res(envelope("Link options must name a DocType."));
		await tick();
		expect(snap.failed.value).toEqual({ company: true });
		expect(snap.reasons.value).toEqual({ company: "Link options must name a DocType." });

		const done = snap.retry();
		g.calls[1].res({ company: ok("ACME") });
		await done;
		expect(snap.reasons.value).toEqual({});
	});

	it("has no message for a lookup that threw", async () => {
		snap.init([company], { key: "K" });
		g.calls[0].rej(new Error("boom"));
		await tick();
		expect(snap.reasons.value).toEqual({});
	});

	it("warns once per failed lookup with the fields and the message", async () => {
		snap.init([company, item], { key: "K", seed: { item: USER_DEFAULT } });
		g.calls[0].res(envelope("nope"));
		await tick();
		expect(warn).toHaveBeenCalledTimes(1);
		expect(warn).toHaveBeenCalledWith("[dashboards] default lookup failed", {
			fields: ["company", "item"],
			message: "nope",
		});
	});

	it("does not warn when every lookup resolved", async () => {
		snap.init([company], { key: "K" });
		g.calls[0].res({ company: ok("ACME") });
		await tick();
		expect(warn).not.toHaveBeenCalled();
	});

	it("flags a field whose Retry failed again, and clears it when a Retry works", async () => {
		snap.init([company], { key: "K" });
		g.calls[0].res({ company: { status: "failed" } });
		await tick();
		expect(snap.retryFailed.value).toEqual({});

		let done = snap.retry();
		g.calls[1].rej(new Error("net"));
		await done;
		expect(snap.retryFailed.value).toEqual({ company: true });

		done = snap.retry();
		g.calls[2].res({ company: ok("ACME") });
		await done;
		expect(snap.retryFailed.value).toEqual({});
	});

	it("marks the fields with a lookup in flight, for the bar's loading hint", async () => {
		snap.init([company, item], { key: "K" });
		expect(snap.loading.value).toEqual({ company: true });
		g.calls[0].res({ company: { status: "failed" } });
		await tick();
		expect(snap.loading.value).toEqual({});

		const done = snap.retry();
		expect(snap.loading.value).toEqual({ company: true });
		g.calls[1].res({ company: ok("ACME") });
		await done;
		expect(snap.loading.value).toEqual({});
	});
});
