import fs from "node:fs";
import { compile } from "@vue/compiler-dom";
import * as Vue from "vue";
import { flushPromises, mount } from "@vue/test-utils";
import { describe, expect, it, vi } from "vitest";
vi.mock("frappe-ui", async () => await import("@/test/frappeUiStubs.js"));
import { Button, FeatherIcon } from "@/test/frappeUiStubs.js";
import ReplyError from "@/components/chat/ReplyError.vue";
import { supportErrorDraft } from "../../../jarvis/public/js/shared/support_error_draft.mjs";
import { turnErrorInfo } from "@/lib/errors";
// Run the actual SFC functions and compiled error-card markup. Chromium covers
// the full view. Router and Retry are observed boundaries, never real writes.
const source = fs.readFileSync("src/views/ChatView.vue", "utf8");
function declaration(name) {
	const start = source.search(new RegExp(`(?:async )?function ${name}\\(`));
	if (start < 0) throw new Error("Missing SFC function " + name);
	return source.slice(start, source.indexOf("\n}", start) + 2);
}
const start = source.lastIndexOf("<div", source.indexOf('v-if="m.error && errorInfo(m).code'));
const end = source.indexOf(
	"</template>",
	source.indexOf('@report="openErrorSupport(m)"', start)
);
const { code } = compile(source.slice(start, end), { mode: "function", prefixIdentifiers: true });
const render = new Function("Vue", code)(Vue);
function deferred() {
	let resolve, reject;
	const promise = new Promise((yes, no) => {
		resolve = yes;
		reject = no;
	});
	return { promise, resolve, reject };
}
function harness({
	enabled = true,
	error = "ws open failed",
	overrides = {},
	mountCard = true,
	index = 0,
	retryIndex = 0,
} = {}) {
	const m = Vue.reactive({
		name: "reply788fixture",
		role: "assistant",
		error,
		modified: "2026-10-29 12:01:07",
		...overrides,
	});
	const s = {
		supportOn: enabled,
		openSupportInFlight: Vue.ref(false),
		hasCurrentMessageSnapshot: Vue.ref(true),
		currentId: Vue.ref("conv788fixture"),
		_shownConvId: "conv788fixture",
		route: { params: { id: "conv788fixture" } },
		messages: Vue.ref([m]),
		errorInfo: (row) => turnErrorInfo(row.error, undefined, { admin: true }),
		failStreakOf: () => 1,
		supportErrorDraft,
		api: {
			getErrorReportDetails: vi.fn(async () => ({
				ok: true,
				data: {
					error: "ws open failed (secrets removed)",
					model: "gpt-5.6-terra",
					run: "89200d04e322",
				},
			})),
		},
		router: { push: vi.fn(async () => undefined) },
		notify: vi.fn(),
		__: (x) => x,
		recentMessagesForSupport: () => ["You: existing generic context"],
		supportStore: { getCopyPref: vi.fn(async () => "No"), setCopyPref: vi.fn() },
		promptSupportCopy: vi.fn(async () => "cancel"),
		explainUnavailable: vi.fn(),
	};
	const actions = new Function(
		...Object.keys(s),
		["canReportError", "openErrorSupport", "openSupport"].map(declaration).join("\n") +
			"\nreturn {canReportError,openErrorSupport,openSupport};"
	)(...Object.values(s));
	const retry = vi.fn(),
		reconnect = vi.fn();
	const w = mountCard
		? mount({
				components: { ReplyError, FeatherIcon, Button },
				render,
				methods: { __: (x) => x },
				setup: () => ({
					openSupportInFlight: s.openSupportInFlight,
					hasCurrentMessageSnapshot: s.hasCurrentMessageSnapshot,
					errorInfo: s.errorInfo,
					msgTime: () => "10:58 AM",
					...actions,
					m,
					mi: index,
					retryIdx: retryIndex,
					retrying: false,
					busy: false,
					retryButtonLabel: "Try again",
					canConnectModel: true,
					failStreakOf: s.failStreakOf,
					sendAgain: vi.fn(),
					canSendAgain: () => true,
					goConnectModel: vi.fn(),
					retry,
					goReconnectSubscription: reconnect,
				}),
		  })
		: null;
	return { s, m, ...actions, w, retry, reconnect };
}
const reportButton = (h) => h.w.findAll("button").find((b) => b.text() === "Report issue");
describe("Report error in the real ChatView card", () => {
	it("keeps Report on an older failure without a Retry control", async () => {
		const h = harness({ index: 0, retryIndex: 2 });
		expect(reportButton(h)).toBeDefined();
		expect(h.w.findAll("button").some((b) => b.text() === "Try again")).toBe(false);
		await reportButton(h).trigger("click");
		await flushPromises();
		expect(h.s.router.push).toHaveBeenCalledOnce();
		h.w.unmount();
	});
	it("keeps reconnect on its own handler", async () => {
		const h = harness({ error: "Please run /login" });
		const b = h.w.findAll("button").find((b) => b.text().startsWith("Reconnect"));
		expect(b).toBeDefined();
		await b.trigger("click");
		expect(h.reconnect).toHaveBeenCalledWith("anthropic");
		expect(h.s.router.push).not.toHaveBeenCalled();
		h.w.unmount();
	});
	it.each([
		["Request timed out", "Try again"],
		["Please run /login", "Reconnect"],
	])("hides %s actions when the message snapshot becomes stale", async (error, label) => {
		const h = harness({ error });
		const action = () => h.w.findAll("button").find((b) => b.text().startsWith(label));
		expect(action()).toBeDefined();
		h.s.hasCurrentMessageSnapshot.value = false;
		await Vue.nextTick();
		expect(action()).toBeUndefined();
		expect(h.retry).not.toHaveBeenCalled();
		expect(h.reconnect).not.toHaveBeenCalled();
		h.w.unmount();
	});
	it("blocks Report while the existing header consent flow waits", async () => {
		const h = harness();
		const d = deferred();
		h.s.supportStore.getCopyPref.mockReturnValue(d.promise);
		const first = h.openSupport();
		await Vue.nextTick();
		expect(reportButton(h).attributes("disabled")).toBeDefined();
		await h.openErrorSupport(h.m);
		expect(h.s.router.push).not.toHaveBeenCalled();
		d.resolve("");
		await first;
		expect(h.s.promptSupportCopy).toHaveBeenCalledOnce();
		expect(h.s.router.push).not.toHaveBeenCalled();
		expect(h.s.openSupportInFlight.value).toBe(false);
		h.w.unmount();
	});

	it("opens a draft carrying the server's scrubbed error and run id, without retry", async () => {
		const h = harness();
		await reportButton(h).trigger("click");
		await flushPromises();
		expect(h.s.api.getErrorReportDetails).toHaveBeenCalledWith(
			"conv788fixture",
			"reply788fixture"
		);
		expect(h.s.router.push).toHaveBeenCalledOnce();
		const query = h.s.router.push.mock.calls[0][0].query;
		expect(h.s.router.push.mock.calls[0][0]).toEqual({
			name: "SupportNew",
			query: supportErrorDraft({
				code: "unreachable",
				conversation: "conv788fixture",
				message: "reply788fixture",
				at: h.m.modified,
				details: (await h.s.api.getErrorReportDetails.mock.results[0].value).data,
			}),
		});
		expect(query.body).toContain("Run: 89200d04e322");
		expect(query.body).toContain("Error text (secrets removed):");
		expect(h.retry).not.toHaveBeenCalled();
		expect(h.s.supportStore.getCopyPref).not.toHaveBeenCalled();
		h.w.unmount();
	});
	it("still opens the draft, with references only, when the details cannot be read", async () => {
		const h = harness();
		h.s.api.getErrorReportDetails.mockRejectedValueOnce(new Error("offline"));
		await reportButton(h).trigger("click");
		await flushPromises();
		const query = h.s.router.push.mock.calls[0][0].query;
		expect(query.body).toContain("Message: reply788fixture");
		expect(query.body).not.toContain("Error text");
		h.w.unmount();
	});
	it.each([
		{ enabled: false },
		{ error: "You cancelled this message" },
		{ overrides: { streaming: 1 } },
		{ overrides: { stopped: 1 } },
		{ overrides: { hidden: 1 } },
		{ overrides: { role: "user" } },
		{ overrides: { name: "" } },
	])("does not offer or invoke Report for %j", async (options) => {
		const h = harness(options);
		expect(reportButton(h)).toBeUndefined();
		await h.openErrorSupport(h.m);
		expect(h.s.router.push).not.toHaveBeenCalled();
		h.w.unmount();
	});
	it.each([
		["Please run /login", "a sign-in the admin reconnects"],
		["Request timed out", "a timeout the user retries"],
		["OpenAI API error: 401 Unauthorized. Incorrect API key", "a key the admin replaces"],
		[
			"All models failed (2): openai_compat/jarvis-pool: 429 for model gpt-5.6-terra " +
				"(last error: usage_limit_reached: The usage limit has been reached) | " +
				"anthropic/claude-opus-5: Failed to authenticate: OAuth session expired and could not be refreshed (auth)",
			"a failover the admin fixes",
		],
	])("offers no Report for %s (%s): the card shows the step", async (error) => {
		const h = harness({ error });
		expect(reportButton(h)).toBeUndefined();
		// A named cause needs no raw text up front: the headline says it, details fold the rest.
		expect(h.w.text()).not.toContain(error);
		await h.openErrorSupport(h.m);
		expect(h.s.router.push).not.toHaveBeenCalled();
		h.w.unmount();
	});
	it.each([
		["ws open failed", "the assistant cannot be reached"],
		["frobnicator jammed", "no rule names the cause"],
		["Error: EPERM: operation not permitted, chmod /data/agent.sqlite", "a server permission"],
		[
			"All models failed (2): openai_compat/jarvis-pool: 429 for model gpt-5.6-terra " +
				"(last error: usage_limit_reached: The usage limit has been reached) | anthropic/claude-...",
			"a failover whose second reason was never received",
		],
	])("offers Report for %s (%s): only support can fix it", async (error) => {
		const h = harness({ error });
		expect(reportButton(h)).toBeDefined();
		h.w.unmount();
	});
	it("folds the raw text under Show details even when no rule names the cause", async () => {
		const h = harness({ error: "frobnicator jammed" });
		expect(h.w.text()).not.toContain("frobnicator jammed");
		await h.w
			.findAll("button")
			.find((b) => b.text() === "Show details")
			.trigger("click");
		expect(h.w.text()).toContain("frobnicator jammed");
		h.w.unmount();
	});
	it("lists each failed model of a failover error under the headline", async () => {
		const h = harness({
			error:
				"All models failed (2): openai_compat/jarvis-pool: 429 for model gpt-5.6-terra " +
				"(last error: usage_limit_reached: The usage limit has been reached) | " +
				"anthropic/claude-opus-5: Failed to authenticate: OAuth session expired and could not be refreshed (auth)",
		});
		expect(h.w.text()).toContain("Jarvis couldn't answer");
		expect(h.w.text()).not.toContain("gpt-5.6-terra");
		await h.w
			.findAll("button")
			.find((b) => b.text() === "Show details")
			.trigger("click");
		const text = h.w.text();
		expect(text).toContain("gpt-5.6-terra");
		expect(text).toContain("Usage limit reached");
		expect(text).toContain("claude-opus-5");
		expect(text).toContain("Anthropic sign-in expired");
		expect(h.w.findAll("button").some((b) => b.text() === "Try again")).toBe(false);
		h.w.unmount();
	});
	it("retains Retry as a separate action", async () => {
		const h = harness();
		await h.w
			.findAll("button")
			.find((b) => b.text().includes("Try again"))
			.trigger("click");
		expect(h.retry).toHaveBeenCalledWith(h.m.name);
		expect(h.s.router.push).not.toHaveBeenCalled();
		h.w.unmount();
	});
	it("ignores a stale card during chat switch", async () => {
		const h = harness({ mountCard: false });
		h.s.currentId.value = "other";
		h.s.route.params.id = "other";
		expect(h.canReportError(h.m)).toBe(false);
		await h.openErrorSupport(h.m);
		expect(h.s.router.push).not.toHaveBeenCalled();
	});
	it("rejects absent messages and mismatched route", async () => {
		const h = harness({ mountCard: false });
		await h.openErrorSupport({ ...h.m, name: "foreign" });
		h.s.route.params.id = "other";
		await h.openErrorSupport(h.m);
		expect(h.s.router.push).not.toHaveBeenCalled();
	});
	it("supports root restored chat and current row metadata", async () => {
		const h = harness({ mountCard: false });
		delete h.s.route.params.id;
		await h.openErrorSupport({ ...h.m, modified: "PRIVATE-OLD" });
		expect(h.s.router.push.mock.calls[0][0].query.body).toContain(h.m.modified);
	});
	it("shares one guard with repeated Report and header clicks", async () => {
		const h = harness();
		const d = deferred();
		h.s.router.push.mockReturnValue(d.promise);
		const first = h.openErrorSupport(h.m);
		await Vue.nextTick();
		expect(reportButton(h).attributes("disabled")).toBeDefined();
		await h.openErrorSupport(h.m);
		await h.openSupport();
		expect(h.s.router.push).toHaveBeenCalledOnce();
		d.resolve();
		await first;
		expect(h.s.openSupportInFlight.value).toBe(false);
		h.w.unmount();
	});
	it.each([true, false])("waits for header navigation (empty=%s)", async (empty) => {
		const h = harness({ mountCard: false });
		if (empty) h.s.recentMessagesForSupport = () => [];
		const header = new Function(
			...Object.keys(h.s),
			declaration("openSupport") + "\nreturn openSupport;"
		)(...Object.values(h.s));
		const d = deferred();
		h.s.router.push.mockReturnValue(d.promise);
		const first = header();
		await flushPromises();
		await h.openErrorSupport(h.m);
		expect(h.s.router.push).toHaveBeenCalledOnce();
		expect(h.s.openSupportInFlight.value).toBe(true);
		d.resolve();
		await first;
		expect(h.s.openSupportInFlight.value).toBe(false);
	});
	it("clears guard on navigation cancellation without false error", async () => {
		const h = harness({ mountCard: false });
		h.s.router.push.mockResolvedValue({ type: 8 });
		await h.openErrorSupport(h.m);
		expect(h.s.openSupportInFlight.value).toBe(false);
		expect(h.s.notify).not.toHaveBeenCalled();
	});
	it("shows safe notice and allows retry after thrown navigation failure", async () => {
		const h = harness({ mountCard: false });
		h.s.router.push.mockRejectedValueOnce(new Error("Bearer PRIVATE-SECRET"));
		await h.openErrorSupport(h.m);
		expect(h.s.openSupportInFlight.value).toBe(false);
		expect(h.s.notify.mock.calls[0][0]).not.toContain("PRIVATE-SECRET");
		await h.openErrorSupport(h.m);
		expect(h.s.router.push).toHaveBeenCalledTimes(2);
	});
});
