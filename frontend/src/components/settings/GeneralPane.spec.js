import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";

/**
 * The Settings Status badge, from a MEMBER's seat (jarvis#711).
 *
 * The badge used to be a hardcoded green "Connected" for anyone who was not an
 * admin, whatever the workspace was doing. These tests pin the replacement, and
 * the one that matters most is the first: a member with no verdict yet - which
 * is EVERY member for the whole first paint, before any fetch resolves - must
 * render the neutral state, not green. A future refactor that reintroduces a
 * green default has to fail here.
 */

// @/stores/shell reads matchMedia at MODULE level, which runs on import, before
// any beforeEach could install a stub. Same hoisted shim the other component
// specs use.
vi.hoisted(() => {
	window.matchMedia = (q) => ({
		matches: false,
		media: q,
		onchange: null,
		addEventListener() {},
		removeEventListener() {},
		addListener() {},
		removeListener() {},
		dispatchEvent: () => false,
	});
});

// frappe-ui's ESM entry does not resolve under vitest. The stubs keep the two
// props these tests read (Badge's label + theme, Button's label) observable in
// the DOM instead of only in component internals - the assertions below are
// about what a member SEES.
vi.mock("frappe-ui", () => {
	const passthrough = (name, tag) => ({
		name,
		props: ["label", "theme", "variant", "iconLeft", "loading", "disabled", "modelValue"],
		template: `<${tag} class="stub-${name.toLowerCase()}" :data-theme="theme" :data-label="label"><slot /></${tag}>`,
	});
	return {
		Badge: passthrough("Badge", "span"),
		Button: passthrough("Button", "button"),
		Switch: passthrough("Switch", "span"),
		ErrorMessage: passthrough("ErrorMessage", "span"),
		toast: { error: vi.fn(), success: vi.fn(), warning: vi.fn() },
		call: vi.fn(),
	};
});

const openSettings = vi.fn();
vi.mock("@/stores/shell", () => ({
	useShellStore: () => ({
		chatContext: null,
		openSettings,
		activityDetail: false,
		notifyEnabled: false,
		notifySupported: false,
		settingsActions: {},
		setActivityDetail: vi.fn(),
		toggleNotify: vi.fn(),
		syncSettingsFromServer: vi.fn(),
	}),
}));

// Shared so the workspace action tests can drive the confirm's answer.
const { confirmMock } = vi.hoisted(() => ({ confirmMock: vi.fn() }));
vi.mock("@/composables/useConfirm", () => ({
	useConfirm: () => ({ confirm: confirmMock }),
}));

// Every network call the pane makes on mount. getUsage / getMySettings /
// workspaceResetState are best-effort in the component and irrelevant here, so
// they resolve empty; the two connection calls are what each test drives.
vi.mock("@/components/JvSpinner.vue", () => ({
	default: { name: "JvSpinner", template: `<span class="stub-spinner"/>` },
}));
vi.mock("@/api", () => ({
	getUsage: vi.fn(() => Promise.resolve(null)),
	getMySettings: vi.fn(() => Promise.resolve({ ok: false })),
	updateMySettings: vi.fn(() => Promise.resolve({ ok: true })),
	workspaceResetState: vi.fn(() => Promise.resolve({})),
	requestWorkspaceReset: vi.fn(() => Promise.resolve({})),
	resetOnboarding: vi.fn(() => Promise.resolve({ ok: true })),
	clearAllHistory: vi.fn(() => Promise.resolve({})),
	getLlmConnectionStatus: vi.fn(() => new Promise(() => {})),
	getLlmConnectionHealth: vi.fn(() => new Promise(() => {})),
}));

vi.mock("@/holidayTouch", () => ({ holidayTouch: { setShown: vi.fn() } }));

import * as api from "@/api";
import { holidayTouch } from "@/holidayTouch";
import { suggestRepliesOn } from "@/lib/suggestRepliesPref";
import { toast } from "frappe-ui";
import GeneralPane from "./GeneralPane.vue";

/** The Status row's badge: its label and its theme, as rendered. */
function badge(w) {
	const el = w.find(".stub-badge");
	if (!el.exists()) return { label: "", theme: "" };
	return { label: el.attributes("data-label") || "", theme: el.attributes("data-theme") || "" };
}

/** Labels of every Button the pane rendered. */
function buttonLabels(w) {
	return w.findAll(".stub-button").map((b) => b.attributes("data-label") || "");
}

async function mountAs({ admin, jarvisAdmin = false }) {
	window.is_system_manager = admin;
	window.is_jarvis_admin = jarvisAdmin;
	const w = mount(GeneralPane);
	await flushPromises();
	return w;
}

/** A member health fetch that never settles: the real first-paint condition. */
const PENDING = () => new Promise(() => {});

beforeEach(() => {
	vi.clearAllMocks();
	api.getUsage.mockImplementation(() => Promise.resolve(null));
	api.getMySettings.mockImplementation(() => Promise.resolve({ ok: false }));
	api.workspaceResetState.mockImplementation(() => Promise.resolve({}));
	api.getLlmConnectionStatus.mockImplementation(PENDING);
	api.getLlmConnectionHealth.mockImplementation(PENDING);
});

afterEach(() => {
	delete window.is_system_manager;
	delete window.is_jarvis_admin;
});

describe("GeneralPane Status badge, member seat", () => {
	// THE regression test for #711. Not "a member with a bad verdict sees red" -
	// this is the degenerate case production actually starts from: the verdict is
	// simply not here yet. The old code answered it with green.
	it("is neutral, never green, before any verdict has arrived", async () => {
		api.getLlmConnectionHealth.mockImplementation(PENDING);
		const w = await mountAs({ admin: false });
		const b = badge(w);
		expect(b.theme).not.toBe("green");
		expect(b.label).not.toBe("Connected");
		expect(b.theme).toBe("gray");
		expect(b.label).toBe("-");
	});

	// The other half of "fail closed": a state the SPA has no mapping for must
	// not fall through to the healthy branch either. A server that grows a fifth
	// verdict, or a truncated payload, both land here.
	it.each([
		["a payload with no state at all", {}],
		["a null payload", null],
		["an unrecognised state", { state: "quiescent" }],
		["an empty state", { state: "" }],
	])("is neutral, never green, for %s", async (_name, payload) => {
		api.getLlmConnectionHealth.mockImplementation(() => Promise.resolve(payload));
		const w = await mountAs({ admin: false });
		const b = badge(w);
		expect(b.theme).not.toBe("green");
		expect(b.label).not.toBe("Connected");
		expect(b.theme).toBe("gray");
	});

	it("shows red Needs attention when the workspace is unwell", async () => {
		api.getLlmConnectionHealth.mockImplementation(() =>
			Promise.resolve({ state: "attention" })
		);
		const w = await mountAs({ admin: false });
		expect(badge(w)).toEqual({ label: "Needs attention", theme: "red" });
	});

	it("shows red Not connected when the assistant is not serving", async () => {
		api.getLlmConnectionHealth.mockImplementation(() => Promise.resolve({ state: "down" }));
		const w = await mountAs({ admin: false });
		expect(badge(w)).toEqual({ label: "Not connected", theme: "red" });
	});

	it("shows blue Applying changes while a save is in flight", async () => {
		api.getLlmConnectionHealth.mockImplementation(() =>
			Promise.resolve({ state: "applying" })
		);
		const w = await mountAs({ admin: false });
		expect(badge(w)).toEqual({ label: "Applying changes", theme: "blue" });
	});

	it("shows green Connected only when the server says ok", async () => {
		api.getLlmConnectionHealth.mockImplementation(() => Promise.resolve({ state: "ok" }));
		const w = await mountAs({ admin: false });
		expect(badge(w)).toEqual({ label: "Connected", theme: "green" });
	});

	// A failed fetch is not a healthy workspace either, and a member has to be
	// able to retry it - the same affordance an admin already had.
	it("falls back to neutral and offers a retry when the fetch fails", async () => {
		api.getLlmConnectionHealth.mockImplementation(() => Promise.reject(new Error("403")));
		const w = await mountAs({ admin: false });
		expect(badge(w).theme).not.toBe("green");
		expect(w.text()).toContain("Connection status is unavailable right now.");
		expect(buttonLabels(w)).toContain("Retry");
	});

	// The member endpoint is the smallest thing that renders the badge; the admin
	// one returns pool shape, model names and profile ids, so a member must never
	// reach it. This also pins that the pane does not simply try both.
	it("never calls the admin connection endpoint", async () => {
		api.getLlmConnectionHealth.mockImplementation(() => Promise.resolve({ state: "ok" }));
		await mountAs({ admin: false });
		expect(api.getLlmConnectionStatus).not.toHaveBeenCalled();
		expect(api.getLlmConnectionHealth).toHaveBeenCalledTimes(1);
	});

	// A member has no attention_reason (the server does not send one) and cannot
	// open the AI models pane: a gated section falls back to General silently, so
	// the button would look like a dead end. The hint has to stand alone.
	it("gives an attention hint with no AI models button and no cause", async () => {
		api.getLlmConnectionHealth.mockImplementation(() =>
			Promise.resolve({ state: "attention" })
		);
		const w = await mountAs({ admin: false });
		expect(buttonLabels(w)).not.toContain("Open AI models");
		const text = w.text();
		expect(text).toContain("Your workspace needs attention.");
		expect(text).not.toContain("Open AI models");
		expect(text).not.toContain("subscription");
	});

	// The disclosure decision, enforced at the surface: whatever is behind
	// "attention", a member sees one sentence. The server sends no reason, so a
	// pane that started rendering one would be inventing it.
	it("renders the same attention copy whatever the server reason would be", async () => {
		const texts = [];
		for (const payload of [
			{ state: "attention" },
			{ state: "attention", attention_reason: "subscription_unverified" },
			{ state: "attention", attention_reason: "turn_error" },
			{ state: "attention", attention_reason: "sync_failed" },
		]) {
			api.getLlmConnectionHealth.mockImplementation(() => Promise.resolve(payload));
			const w = await mountAs({ admin: false });
			texts.push(w.text());
		}
		expect(new Set(texts).size).toBe(1);
	});
});

describe("GeneralPane Status badge, admin seat", () => {
	it("names the expired sign-in and offers Open AI models", async () => {
		api.getLlmConnectionStatus.mockImplementation(() =>
			Promise.resolve({
				health: "attention",
				attention_reason: "subscription_expired",
				attention_detail: {
					upstream: "openai",
					label: "OpenAI",
					since: 1,
					account_ref: "A1",
				},
			})
		);
		const w = await mountAs({ admin: true });
		expect(badge(w)).toEqual({ label: "Needs attention", theme: "red" });
		expect(w.text()).toContain("OpenAI sign-in expired. Open AI models to reconnect it.");
		expect(buttonLabels(w)).toContain("Open AI models");
	});
	it("still uses the admin endpoint and its full payload", async () => {
		api.getLlmConnectionStatus.mockImplementation(() =>
			Promise.resolve({
				pool_mode: true,
				model_count: 3,
				routing_mode: "failover",
				sync_status: "ok (pool_update via admin)",
				proxy_active: true,
				disconnected: false,
				health: "ok",
				attention_reason: "",
			})
		);
		const w = await mountAs({ admin: true });
		expect(api.getLlmConnectionHealth).not.toHaveBeenCalled();
		expect(badge(w)).toEqual({ label: "Connected", theme: "green" });
		expect(w.text()).toContain("3 models");
	});

	// An admin keeps the cause-specific hint and the button that acts on it -
	// #710/#714's work is untouched by the member split.
	it("keeps the per-cause attention hint", async () => {
		api.getLlmConnectionStatus.mockImplementation(() =>
			Promise.resolve({ health: "attention", attention_reason: "sync_failed" })
		);
		const w = await mountAs({ admin: true });
		expect(badge(w)).toEqual({ label: "Needs attention", theme: "red" });
		expect(w.text()).toContain("did not reach your agent");
		expect(buttonLabels(w)).toContain("Open AI models");
	});

	// The admin's own not-yet-known state, which the member state now mirrors.
	it("is neutral before its verdict arrives", async () => {
		api.getLlmConnectionStatus.mockImplementation(PENDING);
		const w = await mountAs({ admin: true });
		expect(badge(w).theme).not.toBe("green");
		expect(badge(w)).toEqual({ label: "-", theme: "gray" });
	});

	// disconnected stays an admin-only distinction: a member gets "down" for the
	// same workspace, so credential presence is never disclosed to them.
	it("keeps Disconnected as its own orange state", async () => {
		api.getLlmConnectionStatus.mockImplementation(() =>
			Promise.resolve({ disconnected: true, health: "down" })
		);
		const w = await mountAs({ admin: true });
		expect(badge(w)).toEqual({ label: "Disconnected", theme: "orange" });
	});
});

it("stacks the three workspace action rows below the sm breakpoint", async () => {
	const w = await mountAs({ admin: true });
	for (const label of ["Reset workspace", "Delete my chats", "Erase and start over"]) {
		const row = w.get(`[data-label="${label}"]`).element.parentElement;
		expect([...row.classList], label).toEqual(
			expect.arrayContaining(["flex-col", "sm:flex-row"])
		);
	}
	w.unmount();
});

describe("GeneralPane Erase and start over button", () => {
	const eraseButton = '[data-label="Erase and start over"]';
	const description =
		"Permanently delete this workspace's content for every user: chats, skills, macros, triggers, approvals, learned patterns, My Preferences, wiki pages and dashboards. Saved Payment Calendar views are reset. This also removes the connection and AI setup, then opens the setup wizard. Uploaded files and the subscription are kept. This cannot be undone.";

	beforeEach(() => {
		confirmMock.mockReset();
		api.resetOnboarding.mockReset();
		api.resetOnboarding.mockImplementation(() => Promise.resolve({ ok: true }));
	});

	it("shows the erase action and its scope to a System Manager", async () => {
		const w = await mountAs({ admin: true });
		expect(w.find(eraseButton).exists()).toBe(true);
		expect(w.text()).toContain("Erase workspace and start over");
		expect(w.text().replace(/\s+/g, " ")).toContain(description);
	});

	it.each([
		["a Jarvis Admin", { admin: false, jarvisAdmin: true }],
		["a member", { admin: false }],
	])("hides the erase action from %s", async (_role, roles) => {
		const w = await mountAs(roles);
		expect(w.find(eraseButton).exists()).toBe(false);
		expect(buttonLabels(w)).toContain("Delete my chats");
	});

	it("does nothing when the danger confirm is dismissed", async () => {
		confirmMock.mockResolvedValue(false);
		const w = await mountAs({ admin: true });
		await w.get(eraseButton).trigger("click");
		await flushPromises();
		expect(confirmMock).toHaveBeenCalledTimes(1);
		expect(api.resetOnboarding).not.toHaveBeenCalled();
	});

	it("full-wipes only after the confirm is accepted", async () => {
		confirmMock.mockResolvedValue(true);
		const w = await mountAs({ admin: true });
		await w.get(eraseButton).trigger("click");
		await flushPromises();
		// The danger confirm must have been the gate, and the call is the
		// CLI-matching full reset (wipe_data=true), not connection-only.
		expect(confirmMock).toHaveBeenCalledTimes(1);
		expect(confirmMock).toHaveBeenCalledWith({
			title: "Erase the workspace for all users?",
			message: description,
			confirmLabel: "Erase and start over",
			danger: true,
		});
		expect(api.resetOnboarding).toHaveBeenCalledWith(true);
		expect(toast.success).toHaveBeenCalledWith("Workspace content erased. Starting setup.");
		// The success reload to /jarvis/onboarding is exercised in the browser
		// flow review — jsdom makes window.location.assign non-stubbable.
	});

	it("shows the erase error when the request fails without a message", async () => {
		confirmMock.mockResolvedValue(true);
		api.resetOnboarding.mockRejectedValueOnce(new Error());
		const w = await mountAs({ admin: true });
		await w.get(eraseButton).trigger("click");
		await flushPromises();
		expect(toast.error).toHaveBeenCalledWith("Could not erase the workspace.");
	});
});

describe("GeneralPane Reset workspace", () => {
	const resetButton = '[data-label="Reset workspace"]';
	const admins = [
		["a System Manager", { admin: true }],
		["a Jarvis Admin", { admin: false, jarvisAdmin: true }],
	];

	async function openResetForm(w) {
		await w.get(resetButton).trigger("click");
		await flushPromises();
	}

	beforeEach(() => {
		// jsdom has no scrollIntoView; openReset() scrolls the form into view.
		Element.prototype.scrollIntoView = vi.fn();
		confirmMock.mockReset();
		api.requestWorkspaceReset.mockReset();
		api.requestWorkspaceReset.mockImplementation(() => Promise.resolve({}));
	});

	afterEach(() => {
		delete Element.prototype.scrollIntoView;
	});

	it.each([
		["Pending Capacity", "No new server is free yet"],
		["Provisioning", "taking longer than usual to start"],
	])("names why a reset in %s timed out", async (status, sentence) => {
		vi.useFakeTimers();
		api.workspaceResetState.mockResolvedValue({ resetting: true, ready: false, status });
		toast.error.mockClear();
		const w = await mountAs({ admin: true });
		await vi.advanceTimersByTimeAsync(16 * 60 * 1000);
		expect(toast.error.mock.calls[0][0]).toContain(sentence);
		w.unmount();
		api.workspaceResetState.mockReset();
		vi.useRealTimers();
	});

	it.each(admins)("puts the reset under Troubleshooting for %s", async (_role, roles) => {
		const w = await mountAs(roles);
		const headings = w.findAll("h3");
		const reset = w.get(resetButton);
		const precedingHeadings = headings.filter(
			(h) =>
				h.element.compareDocumentPosition(reset.element) & Node.DOCUMENT_POSITION_FOLLOWING
		);
		expect(precedingHeadings.at(-1)?.text()).toBe("Troubleshooting");
		expect(headings.at(-1)?.text()).toBe("Danger zone");
		expect(reset.attributes("data-theme")).toBe("gray");
		expect(w.text().replace(/\s+/g, " ")).toContain(
			"Deletes this workspace's container and creates a new one with the same settings, then reconnects automatically. Use it when chat is stuck or does not connect. Chat stops for everyone in this workspace while it runs, usually a few minutes. Chats, skills, macros and AI models are kept, because they are stored on your site, not in the container. The subscription is also kept. Saved Payment Calendar views are reset."
		);
	});

	it("hides Troubleshooting and its reset from a member", async () => {
		const w = await mountAs({ admin: false });
		expect(w.findAll("h3").map((h) => h.text())).not.toContain("Troubleshooting");
		expect(w.find(resetButton).exists()).toBe(false);
	});

	it.each(admins)(
		"offers no destructive options and sends only the reason for %s",
		async (_role, roles) => {
			confirmMock.mockResolvedValue(true);
			const w = await mountAs(roles);
			await openResetForm(w);
			expect(w.get(resetButton).attributes("data-theme")).toBe("gray");
			expect(w.find('input[type="checkbox"]').exists()).toBe(false);
			expect(w.text()).not.toContain("Also delete workspace content");
			expect(w.text()).not.toContain("Also disconnect AI model connections");
			await w.get("textarea").setValue("Chat does not connect.");
			await w.get(resetButton).trigger("click");
			await flushPromises();
			expect(confirmMock).toHaveBeenCalledWith({
				title: "Reset workspace?",
				message:
					"This deletes the workspace's container and creates a new one with the same settings. Chat stops for everyone in this workspace until it reconnects, usually in a few minutes. Chats, skills, macros and AI models are kept. Saved Payment Calendar views are reset. If chat asks you to sign in to your AI account again, open Settings > AI models.",
				confirmLabel: "Reset workspace",
				danger: false,
			});
			expect(api.requestWorkspaceReset.mock.calls).toEqual([["Chat does not connect."]]);
			w.unmount();
		}
	);
});

describe("GeneralPane, Context section", () => {
	it("shows the measured context in use for this chat, under its own unbadged heading", async () => {
		api.getUsage.mockImplementation(() =>
			Promise.resolve({
				chat_tokens: 999,
				context: { used: 42000, capacity: 200000, fresh: true },
			})
		);
		const w = await mountAs({ admin: false });
		expect(w.text()).toContain("42k of 200k context");
		expect(w.text()).toContain("Context");
	});

	it("falls back to not measured yet", async () => {
		api.getUsage.mockImplementation(() =>
			Promise.resolve({
				chat_tokens: 999,
				context: { used: 0, capacity: 0, fresh: false },
			})
		);
		const w = await mountAs({ admin: false });
		expect(w.text()).toContain("Not measured yet");
	});
});

describe("GeneralPane, first load (jarvis-admin-v2#641)", () => {
	it("shows one spinner, not Loading text or the Auto/provider rows, until the connection answers", async () => {
		api.getLlmConnectionStatus.mockImplementation(PENDING);
		const w = await mountAs({ admin: true });
		expect(w.findAll(".stub-spinner")).toHaveLength(1);
		expect(w.text()).not.toContain("Loading");
		expect(w.text()).not.toContain("Auto");
		expect(w.text()).not.toContain("Provider");
	});

	it("waits for every first fetch, not just the connection", async () => {
		api.getLlmConnectionStatus.mockImplementation(() =>
			Promise.resolve({ pool_mode: true, model_count: 2, health: "ok" })
		);
		api.getUsage.mockImplementation(PENDING);
		const w = await mountAs({ admin: true });
		expect(w.find(".stub-spinner").exists()).toBe(true);
	});

	it("shows the real rows, and no spinner, once everything answers", async () => {
		api.getLlmConnectionStatus.mockImplementation(() =>
			Promise.resolve({ pool_mode: true, model_count: 2, health: "ok" })
		);
		const w = await mountAs({ admin: true });
		expect(w.find(".stub-spinner").exists()).toBe(false);
		expect(w.text()).not.toContain("Loading");
		expect(w.text()).toContain("2 models");
	});

	it("shows the error line, not a spinner or placeholder rows, when the first load fails", async () => {
		api.getLlmConnectionStatus.mockImplementation(() => Promise.reject(new Error("x")));
		const w = await mountAs({ admin: true });
		expect(w.find(".stub-spinner").exists()).toBe(false);
		expect(w.text()).toContain("Connection status is unavailable");
		expect(w.text()).not.toContain("Loading");
		expect(w.text()).not.toContain("Auto");
		expect(w.text()).not.toContain("Provider");
	});

	it("shows the pane after 12 s even if a call stalls, with a small spinner on Connection", async () => {
		vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
		try {
			api.getLlmConnectionStatus.mockImplementation(PENDING);
			const w = await mountAs({ admin: true });
			expect(w.find('[style*="display: none"]').exists()).toBe(true);
			expect(w.findAll(".stub-spinner")).toHaveLength(1);

			await vi.advanceTimersByTimeAsync(12100);

			// The pane-wide spinner is gone and the body shows; Connection, still
			// waiting on its call, keeps a spinner of its own.
			expect(w.find('[style*="display: none"]').exists()).toBe(false);
			expect(w.findAll(".stub-spinner")).toHaveLength(1);
			expect(w.text()).toContain("Danger zone");
		} finally {
			vi.useRealTimers();
		}
	});

	it("starts its fetches together instead of one after another", async () => {
		api.getUsage.mockImplementation(PENDING);
		await mountAs({ admin: true });
		expect(api.getLlmConnectionStatus).toHaveBeenCalledTimes(1);
		expect(api.getMySettings).toHaveBeenCalledTimes(1);
	});
});

describe("GeneralPane personal suggested-replies switch", () => {
	const row = (w) =>
		w
			.findAllComponents({ name: "ToggleRow" })
			.find((r) => r.props("title") === "Suggest follow-up replies");

	it("is on by default and follows the server row when it says off", async () => {
		const w = await mountAs({ admin: false });
		expect(row(w).props("modelValue")).toBe(true);
		api.getMySettings.mockImplementation(() =>
			Promise.resolve({ ok: true, data: { suggest_replies: 0 } })
		);
		const off = await mountAs({ admin: false });
		expect(row(off).props("modelValue")).toBe(false);
		expect(suggestRepliesOn.value).toBe(false);
	});

	it("saves suggest_replies, then hides the chips in the open chat", async () => {
		suggestRepliesOn.value = true;
		const w = await mountAs({ admin: false });
		row(w).vm.$emit("update:modelValue", false);
		await flushPromises();
		expect(api.updateMySettings).toHaveBeenCalledWith({ suggest_replies: 0 });
		expect(suggestRepliesOn.value).toBe(false);
		row(w).vm.$emit("update:modelValue", true);
		await flushPromises();
		expect(api.updateMySettings).toHaveBeenLastCalledWith({ suggest_replies: 1 });
		expect(suggestRepliesOn.value).toBe(true);
	});

	it("puts the switch back when the save fails", async () => {
		suggestRepliesOn.value = true;
		api.updateMySettings.mockImplementationOnce(() => Promise.reject(new Error("nope")));
		const w = await mountAs({ admin: false });
		row(w).vm.$emit("update:modelValue", false);
		await flushPromises();
		expect(row(w).props("modelValue")).toBe(true);
		expect(suggestRepliesOn.value).toBe(true);
		expect(toast.error).toHaveBeenCalled();
	});
});

describe("GeneralPane personal holiday switch", () => {
	const row = (w) =>
		w
			.findAllComponents({ name: "ToggleRow" })
			.find((r) => r.props("title") === "Show holiday touches");

	it("is on by default and follows the server row when it says off", async () => {
		const w = await mountAs({ admin: false });
		expect(row(w).props("modelValue")).toBe(true);
		api.getMySettings.mockImplementation(() =>
			Promise.resolve({ ok: true, data: { show_holiday_touches: 0 } })
		);
		const off = await mountAs({ admin: false });
		expect(row(off).props("modelValue")).toBe(false);
		expect(holidayTouch.setShown).toHaveBeenCalledWith(false);
	});

	it("saves show_holiday_touches, then tells the page", async () => {
		const w = await mountAs({ admin: false });
		row(w).vm.$emit("update:modelValue", false);
		await flushPromises();
		expect(api.updateMySettings).toHaveBeenCalledWith({ show_holiday_touches: 0 });
		expect(holidayTouch.setShown).toHaveBeenCalledWith(false);
		expect(row(w).props("modelValue")).toBe(false);
		row(w).vm.$emit("update:modelValue", true);
		await flushPromises();
		expect(api.updateMySettings).toHaveBeenLastCalledWith({ show_holiday_touches: 1 });
	});

	it("puts the switch back and says so when the save fails", async () => {
		api.updateMySettings.mockImplementationOnce(() => Promise.reject(new Error("nope")));
		const w = await mountAs({ admin: false });
		row(w).vm.$emit("update:modelValue", false);
		await flushPromises();
		expect(row(w).props("modelValue")).toBe(true);
		expect(holidayTouch.setShown).not.toHaveBeenCalled();
		expect(toast.error).toHaveBeenCalled();
	});

	it("says what it does in words that hold on a white-label site", async () => {
		const w = await mountAs({ admin: false });
		expect(row(w).props("help")).toBe("Holiday and birthday greetings on the welcome screen.");
		expect(row(w).props("help")).not.toMatch(/jarvis/i);
	});

	it("stays disabled until the settings have answered, then turns on", async () => {
		let answer;
		api.getMySettings.mockImplementation(() => new Promise((resolve) => (answer = resolve)));
		const w = mount(GeneralPane);
		await flushPromises();
		expect(row(w).props("disabled")).toBe(true);
		answer({ ok: true, data: { show_holiday_touches: 0 } });
		await flushPromises();
		expect(row(w).props("disabled")).toBe(false);
		expect(row(w).props("modelValue")).toBe(false);
	});

	it("is usable once the settings call has failed, with the default (on)", async () => {
		api.getMySettings.mockImplementation(() => Promise.reject(new Error("offline")));
		const w = await mountAs({ admin: false });
		expect(row(w).props("disabled")).toBe(false);
		expect(row(w).props("modelValue")).toBe(true);
	});

	it("is disabled while a save runs, and a second change during it is ignored", async () => {
		let finish;
		api.updateMySettings.mockImplementationOnce(
			() => new Promise((resolve) => (finish = resolve))
		);
		const w = await mountAs({ admin: false });
		row(w).vm.$emit("update:modelValue", false);
		await flushPromises();
		expect(row(w).props("disabled")).toBe(true);
		row(w).vm.$emit("update:modelValue", true);
		await flushPromises();
		expect(api.updateMySettings).toHaveBeenCalledTimes(1);
		finish({ ok: true });
		await flushPromises();
		expect(row(w).props("disabled")).toBe(false);
		expect(row(w).props("modelValue")).toBe(false);
		expect(holidayTouch.setShown).toHaveBeenCalledWith(false);
	});

	it("is enabled again after a failed save", async () => {
		api.updateMySettings.mockImplementationOnce(() => Promise.reject(new Error("nope")));
		const w = await mountAs({ admin: false });
		row(w).vm.$emit("update:modelValue", false);
		await flushPromises();
		expect(row(w).props("disabled")).toBe(false);
	});
});
