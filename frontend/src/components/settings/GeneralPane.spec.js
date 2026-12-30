import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";

/** Settings, General: personal switches, workspace reset, and the Danger zone. */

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

// frappe-ui's ESM entry does not resolve under vitest. The stubs keep the props
// these tests read (Button's label + theme) observable in the DOM.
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
		toast: { error: vi.fn(), success: vi.fn(), warning: vi.fn(), info: vi.fn() },
		call: vi.fn(),
	};
});

const openSettings = vi.fn();
const loadConversations = vi.fn();
const settingsActions = {};
vi.mock("@/stores/shell", () => ({
	useShellStore: () => ({
		chatContext: null,
		openSettings,
		loadConversations,
		activityDetail: false,
		notifyEnabled: false,
		notifySupported: false,
		settingsActions,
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
	clearChatHistory: vi.fn(() => Promise.resolve({ ok: true, deleted: 2 })),
}));

// It asks the server on its own and has its own spec.
vi.mock("@/components/settings/MyWhatsApp.vue", () => ({ default: { template: "<i />" } }));

vi.mock("@/holidayTouch", () => ({ holidayTouch: { setShown: vi.fn() } }));

import * as api from "@/api";
import { holidayTouch } from "@/holidayTouch";
import { suggestRepliesOn } from "@/lib/suggestRepliesPref";
import { toast } from "frappe-ui";
import { CLEAR_HISTORY_CONFIRM } from "@/lib/clearHistory";
import GeneralPane from "./GeneralPane.vue";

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

/** A fetch that never settles. */
const PENDING = () => new Promise(() => {});

beforeEach(() => {
	vi.clearAllMocks();
	api.getUsage.mockImplementation(() => Promise.resolve(null));
	api.getMySettings.mockImplementation(() => Promise.resolve({ ok: false }));
	api.workspaceResetState.mockImplementation(() => Promise.resolve({}));
});

afterEach(() => {
	delete window.is_system_manager;
	delete window.is_jarvis_admin;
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

describe("GeneralPane Delete my chats", () => {
	const button = '[data-label="Delete my chats"]';
	async function clickDelete({ confirmed = true } = {}) {
		confirmMock.mockResolvedValue(confirmed);
		const w = await mountAs({ admin: false });
		await w.get(button).trigger("click");
		await flushPromises();
		return w;
	}

	beforeEach(() => {
		confirmMock.mockReset();
		api.clearChatHistory.mockReset();
		api.clearChatHistory.mockResolvedValue({ ok: true, deleted: 2 });
	});
	afterEach(() => {
		delete settingsActions.clearAllHistory;
	});

	it("works with no chat open: asks, deletes, says so and reloads the list", async () => {
		const w = await clickDelete();
		expect(w.text()).not.toContain("Open a conversation to use this.");
		expect(confirmMock).toHaveBeenCalledWith({
			title: "Delete your chats?",
			message: CLEAR_HISTORY_CONFIRM,
			confirmLabel: "Delete my chats",
			danger: true,
		});
		expect(api.clearChatHistory).toHaveBeenCalledTimes(1);
		expect(toast.success).toHaveBeenCalledWith("Your chats were deleted.");
		expect(loadConversations).toHaveBeenCalledTimes(1);
	});

	it("deletes nothing when the confirm is dismissed", async () => {
		await clickDelete({ confirmed: false });
		expect(confirmMock).toHaveBeenCalledTimes(1);
		expect(api.clearChatHistory).not.toHaveBeenCalled();
		expect(loadConversations).not.toHaveBeenCalled();
	});

	it("leaves it to ChatView, once, when a chat is open", async () => {
		settingsActions.clearAllHistory = vi.fn();
		await clickDelete();
		expect(settingsActions.clearAllHistory).toHaveBeenCalledTimes(1);
		expect(confirmMock).not.toHaveBeenCalled();
		expect(api.clearChatHistory).not.toHaveBeenCalled();
	});

	it("says which chats were kept", async () => {
		api.clearChatHistory.mockResolvedValue({ deleted: 3, skipped: 1, kept: ["a"] });
		await clickDelete();
		expect(toast.info.mock.calls[0][0]).toContain("1 chat was kept");
		expect(toast.success).not.toHaveBeenCalled();
	});

	it("reports chats that could not be deleted as an error", async () => {
		api.clearChatHistory.mockResolvedValue({ deleted: 1, failed: 1, failed_names: ["a"] });
		await clickDelete();
		expect(toast.error.mock.calls[0][0]).toContain(
			"1 chat was not deleted and no reason was sent."
		);
		expect(toast.success).not.toHaveBeenCalled();
	});

	it("on a failed request warns that some may be gone, escapes it, and reloads", async () => {
		const err = Object.assign(new Error("x"), { status: 500, messages: ["Busy & <b>x"] });
		api.clearChatHistory.mockRejectedValue(err);
		await clickDelete();
		const said = toast.error.mock.calls[0][0];
		expect(said).toContain("Some chats may already have been deleted.");
		expect(said).toContain("Busy &amp;");
		expect(said).not.toContain("<b>");
		expect(loadConversations).toHaveBeenCalledTimes(1);
	});

	it("ignores a second click while the first is running", async () => {
		api.clearChatHistory.mockImplementation(PENDING);
		const w = await clickDelete();
		await w.get(button).trigger("click");
		await flushPromises();
		expect(api.clearChatHistory).toHaveBeenCalledTimes(1);
	});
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

describe("GeneralPane sections", () => {
	it.each([
		["a member", { admin: false }, ["Behavior", "Danger zone"]],
		["an admin", { admin: true }, ["Behavior", "Troubleshooting", "Danger zone"]],
	])("shows %s no connection, context or token usage", async (_role, roles, headings) => {
		const w = await mountAs(roles);
		expect(w.findAll("h3").map((h) => h.text())).toEqual(headings);
	});

	// get_usage reads every message the user has; General must not pay for it.
	it("loads only the saved preferences", async () => {
		await mountAs({ admin: false });
		expect(api.getMySettings).toHaveBeenCalledTimes(1);
		expect(api.getUsage).not.toHaveBeenCalled();
	});
});

describe("GeneralPane, first load (jarvis-admin-v2#641)", () => {
	it("shows one spinner until the preferences answer, then the pane", async () => {
		let answer;
		api.getMySettings.mockImplementation(() => new Promise((resolve) => (answer = resolve)));
		const w = await mountAs({ admin: true });
		expect(w.findAll(".stub-spinner")).toHaveLength(1);
		expect(w.find('[style*="display: none"]').exists()).toBe(true);
		answer({ ok: true, data: {} });
		await flushPromises();
		expect(w.find(".stub-spinner").exists()).toBe(false);
		expect(w.find('[style*="display: none"]').exists()).toBe(false);
	});

	it("shows the pane after 12 s even if the call stalls", async () => {
		vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
		try {
			api.getMySettings.mockImplementation(PENDING);
			const w = await mountAs({ admin: true });
			expect(w.find('[style*="display: none"]').exists()).toBe(true);
			await vi.advanceTimersByTimeAsync(12100);
			expect(w.find('[style*="display: none"]').exists()).toBe(false);
			expect(w.find(".stub-spinner").exists()).toBe(false);
			expect(w.text()).toContain("Danger zone");
		} finally {
			vi.useRealTimers();
		}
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

describe("approval notification switches (#3226)", () => {
	const rows = (w) =>
		w
			.findAllComponents({ name: "ToggleRow" })
			.filter((r) =>
				/^My (chats|documents)$|^Reviews assigned|^Items I can/.test(r.props("title"))
			);
	afterEach(() => {
		delete window.approval_notices_enabled;
		api.getMySettings.mockResolvedValue({ ok: false });
	});

	it("are absent while the site switch is off", async () => {
		const w = await mountAs({ admin: false });
		await flushPromises();
		expect(rows(w)).toHaveLength(0);
	});

	it("are not shown as on when loading failed; Retry brings the saved values", async () => {
		window.approval_notices_enabled = true;
		api.getMySettings.mockResolvedValue({ ok: false });
		const w = await mountAs({ admin: false });
		await flushPromises();
		expect(rows(w)).toHaveLength(0);
		expect(w.text()).toContain("Your choices could not be loaded.");
		const retry = () => w.get(`[data-label="Retry"]`);
		api.getMySettings.mockRejectedValueOnce(new Error("down"));
		await retry().trigger("click");
		await flushPromises();
		expect(rows(w)).toHaveLength(0);
		api.getMySettings.mockResolvedValue({ ok: true, data: { notify_my_chats: 0 } });
		await retry().trigger("click");
		await flushPromises();
		expect(rows(w).map((r) => r.props("modelValue"))).toEqual([false, true, true, true]);
		expect(w.text()).not.toContain("could not be loaded");
	});

	it("show what is saved, save one at a time, and go back when saving fails", async () => {
		window.approval_notices_enabled = true;
		api.getMySettings.mockResolvedValue({ ok: true, data: { notify_reviews: 0 } });
		const w = await mountAs({ admin: false });
		await flushPromises();
		const state = () => rows(w).map((r) => r.props("modelValue"));
		expect(state()).toEqual([true, true, false, true]);
		api.updateMySettings.mockClear();
		rows(w)[0].vm.$emit("update:modelValue", false);
		await flushPromises();
		expect(api.updateMySettings).toHaveBeenCalledWith({ notify_my_chats: 0 });
		expect(state()[0]).toBe(false);
		api.updateMySettings.mockRejectedValueOnce(new Error("no"));
		rows(w)[1].vm.$emit("update:modelValue", false);
		await flushPromises();
		expect(state()[1]).toBe(true);
	});
});
