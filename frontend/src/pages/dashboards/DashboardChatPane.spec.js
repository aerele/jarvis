import fs from "fs";
import path from "path";
import { describe, it, expect, vi, beforeAll, beforeEach, afterEach } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";

/**
 * jarvis#884 - dashboard builds no longer land as a canvas artifact; the new
 * save_dashboard tool saves a Jarvis Dashboard row directly and publishes a
 * realtime {kind: "dashboard", conversation_id, name} frame on the SAME
 * jarvis:event channel every other turn frame already rides. This pins that
 * the pane recognises the new frame kind, gates it on OUR conversation the
 * same way every other frame here does, and bubbles it up as emit("dashboard",
 * {name}) for the page to load.
 */

// Deterministic per-user storage keys without touching real localStorage
// (WikiTab.spec.js precedent: jsdom's localStorage is not reliably usable
// here). The pane's conversation slot is seeded to a known id up front so a
// realtime frame naming it passes the "OUR conversation" gate.
const dashboardConversation = vi.hoisted(() => ({ slot: null }));
vi.mock("@vueuse/core", async (importOriginal) => {
	const actual = await importOriginal();
	const { ref } = await import("vue");
	return {
		...actual,
		useStorage: (key, initial) => {
			if (!key.startsWith("jarvis-dash-conv-")) return ref(initial);
			const slot = ref("conv1");
			dashboardConversation.slot = slot;
			return slot;
		},
	};
});

vi.mock("@/data/session", () => ({ session: { user: "u@x.com" } }));
// A getter, so a test can give the agent an admin-set name (an XSS probe).
const brand = vi.hoisted(() => ({ name: "Jarvis" }));
vi.mock("@/branding", () => ({
	brand: {
		get agentName() {
			return brand.name;
		},
	},
}));

vi.mock("frappe-ui", () => ({
	Button: {
		name: "Button",
		props: [
			"label",
			"tooltip",
			"disabled",
			"loading",
			"variant",
			"icon",
			"iconLeft",
			"iconRight",
		],
		emits: ["click"],
		template: `<button :disabled="disabled" @click="$emit('click')"><slot name="prefix" /><slot>{{ label }}</slot></button>`,
	},
	Dropdown: { name: "Dropdown", props: ["options"], template: "<div><slot /></div>" },
	FeatherIcon: { name: "FeatherIcon", template: "<i />" },
	TabButtons: { name: "TabButtons", props: ["buttons", "modelValue"], template: "<div />" },
	toast: { success: vi.fn(), error: vi.fn(), info: vi.fn() },
}));

vi.mock("@/components/JvSpinner.vue", () => ({
	default: { name: "JvSpinner", template: "<i />" },
}));
vi.mock("@/components/VoiceRecorder.vue", () => ({
	default: { name: "VoiceRecorder", template: "<i />" },
}));
vi.mock("@/components/chat/AskCard.vue", () => ({
	default: { name: "AskCard", template: "<div />" },
}));
vi.mock("@/components/chat/ContextRing.vue", () => ({
	default: {
		name: "ContextRing",
		props: ["context", "compacting", "compacted"],
		template: "<div />",
	},
}));
vi.mock("@/components/chat/CompactDialog.vue", () => ({
	default: { name: "CompactDialog", template: "<div />" },
}));
vi.mock("@/components/chat/ModelEffortPicker.vue", () => ({
	default: { name: "ModelEffortPicker", template: "<div />" },
}));
vi.mock("@/stores/shell", () => ({ useShellStore: () => ({ openSettings: vi.fn() }) }));
vi.mock("@/markdown", () => ({ renderMarkdown: (s) => s }));

const api = vi.hoisted(() => ({
	sendDashboardChat: vi.fn(async () => ({ ok: true, conversation_id: "conv1" })),
	getDashboardConversation: vi.fn(async () => ({ messages: [] })),
	listDashboardConversations: vi.fn(async () => ({ rows: [] })),
}));
vi.mock("@/api/dashboards", () => api);
vi.mock("@/api", () => ({
	listPendingConfirmations: vi.fn(async () => ({ ok: true, data: { pending: [] } })),
	confirmTool: vi.fn(),
	dismissTool: vi.fn(),
	getChatUiSettings: vi.fn(async () => ({})),
	setConversationModel: vi.fn(async () => ({ ok: true })),
	setConversationThinking: vi.fn(async () => ({ ok: true })),
	getConversationContext: vi.fn(async () => null),
	compactConversation: vi.fn(async () => ({ ok: true })),
	retryMessage: vi.fn(async () => ({ ok: true, run_id: "r2" })),
	getErrorReportDetails: vi.fn(async () => ({
		ok: true,
		data: { error: "Request timed out", model: "gpt-5.6-terra", run: "89200d04e322" },
	})),
}));
const routerPush = vi.hoisted(() => vi.fn(async () => undefined));
const appRouter = vi.hoisted(() => ({ router: null }));
// resolve() is the APP's own router (frontend/src/router/index.js: its base, its Conversation route),
// loaded in beforeAll, so the href the pane opens is the one the app builds. Only the chat view the
// router imports statically is stubbed.
vi.mock("@/views/ChatView.vue", () => ({ default: { template: "<div />" } }));
vi.mock("vue-router", async (importOriginal) => {
	const actual = await importOriginal();
	return {
		...actual,
		useRouter: () => ({ push: routerPush, resolve: (to) => appRouter.router.resolve(to) }),
	};
});
beforeAll(async () => {
	appRouter.router = (await import("@/router/index.js")).default;
});

import {
	confirmTool,
	dismissTool,
	getConversationContext,
	listPendingConfirmations,
	retryMessage,
} from "@/api";
import { toast } from "frappe-ui";
import DashboardChatPane from "./DashboardChatPane.vue";

// useJarvisTheme() (AskCard's paletteVars binding) reads the OS color scheme
// on its first call; jsdom has no matchMedia at all.
window.matchMedia =
	window.matchMedia ||
	(() => ({
		matches: false,
		addEventListener: vi.fn(),
		removeEventListener: vi.fn(),
	}));

function fakeSocket() {
	let handler = null;
	return {
		on: vi.fn((event, fn) => {
			if (event === "jarvis:event") handler = fn;
		}),
		off: vi.fn(),
		fire(payload) {
			handler && handler(payload);
		},
	};
}

// Every pane a test mounts is unmounted after it, so no timer of one test runs in the next.
const mounted = [];
afterEach(() => {
	while (mounted.length) mounted.pop().unmount();
	dashboardConversation.slot = null;
});

function mountPane({ socket = fakeSocket() } = {}) {
	const wrapper = mount(DashboardChatPane, {
		global: { provide: { $socket: socket } },
	});
	mounted.push(wrapper);
	return { wrapper, socket };
}

describe('DashboardChatPane realtime: kind="dashboard"', () => {
	beforeEach(() => {
		api.sendDashboardChat.mockClear();
		api.getDashboardConversation.mockClear();
	});

	it("emits dashboard with the saved row's name for OUR conversation", async () => {
		const { wrapper, socket } = mountPane();
		await flushPromises();
		socket.fire({ kind: "dashboard", conversation_id: "conv1", name: "DASH-001" });
		await flushPromises();
		expect(wrapper.emitted("dashboard")).toEqual([[{ name: "DASH-001" }]]);
	});

	it("ignores a dashboard frame for a DIFFERENT conversation", async () => {
		const { wrapper, socket } = mountPane();
		await flushPromises();
		socket.fire({ kind: "dashboard", conversation_id: "some-other-conv", name: "DASH-002" });
		await flushPromises();
		expect(wrapper.emitted("dashboard")).toBeUndefined();
	});

	it("never schedules a transcript refetch for a dashboard frame (canvas precedent)", async () => {
		const { wrapper, socket } = mountPane();
		await flushPromises();
		api.getDashboardConversation.mockClear();
		socket.fire({ kind: "dashboard", conversation_id: "conv1", name: "DASH-003" });
		// scheduleRefetch debounces 300ms; give it a chance to fire and confirm it never does
		await new Promise((r) => setTimeout(r, 350));
		expect(api.getDashboardConversation).not.toHaveBeenCalled();
	});
});

describe("DashboardChatPane surfaces a run that failed before its first token", () => {
	// The transcript row for such a run has EMPTY content and the reason in
	// `error`. Filtering bubbles on content alone dropped it, so a rate-limited
	// or failed build showed nothing at all and the composer silently unlocked.
	it("renders the error reason for an empty errored assistant row", async () => {
		localStorage.setItem("jarvis-dash-conv-u@x.com", "conv1");
		api.getDashboardConversation.mockResolvedValueOnce({
			conversation: { name: "conv1" },
			messages: [
				{ name: "m1", role: "user", content: "Build me a dashboard" },
				{
					name: "m2",
					role: "assistant",
					content: "",
					error: "API rate limit reached. Please try again later.",
				},
			],
		});
		const { wrapper } = mountPane();
		await flushPromises();
		const note = wrapper.find("[data-reply-error]");
		expect(note.exists()).toBe(true);
		// The row renders the classified headline and guidance. A named cause
		// never shows the raw provider text, and there is no Details toggle.
		expect(note.text()).toContain("Too many requests right now");
		expect(note.text()).not.toContain("API rate limit reached");
		expect(note.findAll("button").some((b) => b.text() === "Details")).toBe(false);
		localStorage.removeItem("jarvis-dash-conv-u@x.com");
	});
});

describe("DashboardChatPane failed-turn card names the exact cause", () => {
	async function mountWithError(error) {
		localStorage.setItem("jarvis-dash-conv-u@x.com", "conv1");
		api.getDashboardConversation.mockResolvedValueOnce({
			conversation: { name: "conv1" },
			messages: [
				{ name: "m1", role: "user", content: "Build me a dashboard" },
				{ name: "m2", role: "assistant", content: "", error },
			],
		});
		const { wrapper } = mountPane();
		await flushPromises();
		localStorage.removeItem("jarvis-dash-conv-u@x.com");
		return wrapper.find("[data-reply-error]");
	}

	it("Report error opens a ticket draft carrying the scrubbed error and run id", async () => {
		window.support_available = true;
		window.has_support_access = true;
		try {
			const note = await mountWithError("ws open failed");
			const report = note.findAll("button").find((b) => b.text() === "Report issue");
			expect(report).toBeTruthy();
			await report.trigger("click");
			await flushPromises();
			expect(routerPush).toHaveBeenCalledOnce();
			const { name, query } = routerPush.mock.calls[0][0];
			expect(name).toBe("SupportNew");
			expect(query.body).toContain("Conversation: conv1");
			expect(query.body).toContain("Run: 89200d04e322");
			expect(query.body).toContain("Error text (secrets removed):\nRequest timed out");
		} finally {
			delete window.support_available;
			delete window.has_support_access;
			routerPush.mockClear();
		}
	});

	it("shows no Report error where support is off", async () => {
		const note = await mountWithError("ws open failed");
		expect(note.findAll("button").some((b) => b.text() === "Report issue")).toBe(false);
	});

	it("shows no Report error on a failure the user or admin can fix", async () => {
		window.support_available = true;
		window.has_support_access = true;
		try {
			const note = await mountWithError("Please run /login");
			expect(note.findAll("button").some((b) => b.text() === "Report issue")).toBe(false);
		} finally {
			delete window.support_available;
			delete window.has_support_access;
		}
	});

	it("folds each failed model under Show details", async () => {
		const note = await mountWithError(
			"All models failed (2): openai_compat/jarvis-pool: 429 All credentials for model gpt-5.6-terra are cooling down (last error: usage_limit_reached: The usage limit has been reached); Retry-After: 169907 seconds (rate_limit) | anthropic/claude-opus-5: Failed to authenticate: OAuth session expired and could not be refreshed (auth)."
		);
		expect(note.text()).toContain("Jarvis couldn't answer");
		expect(note.text()).not.toContain("gpt-5.6-terra");
		await note
			.findAll("button")
			.find((b) => b.text() === "Show details")
			.trigger("click");
		expect(note.text()).toContain("gpt-5.6-terra");
		expect(note.text()).toContain("Usage limit reached");
		expect(note.text()).toContain("claude-opus-5");
	});

	it("keeps the raw text under Show details when it is the only reason", async () => {
		const note = await mountWithError("zzq unclassifiable backend failure 4821");
		expect(note.text()).not.toContain("zzq unclassifiable backend failure 4821");
		await note
			.findAll("button")
			.find((b) => b.text() === "Show details")
			.trigger("click");
		expect(note.find("[data-re-details]").text()).toContain(
			"zzq unclassifiable backend failure 4821"
		);
	});
});

describe("DashboardChatPane hides a jarvis-goto block from the prose", () => {
	// The block is a hand-off for the main chat. Here it is dropped, not rendered:
	// the pane's renderMarkdown double is the identity, so any text left in the
	// bubble is text the user would read.
	const seed = async (content) => {
		localStorage.setItem("jarvis-dash-conv-u@x.com", "conv1");
		api.getDashboardConversation.mockResolvedValueOnce({
			conversation: { name: "conv1" },
			messages: [
				{ name: "m1", role: "user", content: "Show the cash view" },
				{ name: "m2", role: "assistant", content },
			],
		});
		const { wrapper } = mountPane();
		await flushPromises();
		localStorage.removeItem("jarvis-dash-conv-u@x.com");
		return wrapper;
	};
	const gotoBlock = (page) =>
		"```jarvis-goto\n" + JSON.stringify({ page, prompt: "Cash by month" }) + "\n```";

	for (const page of ["dashboards", "payment-calendar"]) {
		it(`strips a ${page} goto and keeps the prose around it`, async () => {
			const wrapper = await seed(`Opening that.\n\n${gotoBlock(page)}\n\nAnything else?`);
			const text = wrapper.text();
			expect(text).toContain("Opening that.");
			expect(text).toContain("Anything else?");
			expect(text).not.toContain("jarvis-goto");
			expect(text).not.toContain("Cash by month");
		});
	}

	it("strips a goto that is not valid JSON, so no raw fence shows", async () => {
		const wrapper = await seed("Hold on.\n\n```jarvis-goto\n{not json\n```");
		expect(wrapper.text()).toContain("Hold on.");
		expect(wrapper.text()).not.toContain("jarvis-goto");
		expect(wrapper.text()).not.toContain("not json");
	});
});

describe("DashboardChatPane history menu", () => {
	it("labels a never-titled thread as untitled, not with the 'New chat' placeholder", async () => {
		api.listDashboardConversations.mockResolvedValueOnce({
			rows: [
				{ name: "c-titled", title: "Receivables by customer" },
				{ name: "c-saved", title: "New chat", dashboard_title: "Cash dashboard" },
				{ name: "c-untitled", title: "New chat" },
			],
		});
		const { wrapper } = mountPane();
		await flushPromises();
		const labels = wrapper
			.findComponent({ name: "Dropdown" })
			.props("options")
			.map((o) => o.label);
		expect(labels).toEqual([
			"Receivables by customer",
			"Cash dashboard",
			"Untitled dashboard chat",
		]);
	});
});

describe("DashboardChatPane typed replies to its parked cards (PR-3b)", () => {
	const cards = [
		{
			token: "tok-late",
			conversation: "conv1",
			tool: "create_doc",
			created_at: 200,
			pending_card_safe: true,
		},
		{
			token: "tok-early",
			conversation: "conv1",
			tool: "create_doc",
			created_at: 100,
			pending_card_safe: true,
		},
	];

	async function typeAndSend(wrapper, text) {
		const box = wrapper.find("textarea");
		await box.setValue(text);
		await box.trigger("keydown", { key: "Enter" });
		await flushPromises();
	}

	it("sends the cards' tokens in the order shown, like ChatView", async () => {
		listPendingConfirmations.mockResolvedValue({ ok: true, data: { pending: cards } });
		api.sendDashboardChat.mockClear();
		const { wrapper } = mountPane();
		await flushPromises();
		await typeAndSend(wrapper, "discard 1");
		expect(api.sendDashboardChat.mock.calls[0].at(-1)).toEqual(["tok-early", "tok-late"]);
		listPendingConfirmations.mockResolvedValue({ ok: true, data: { pending: [] } });
	});

	it("drops the card a typed no discarded", async () => {
		listPendingConfirmations.mockResolvedValueOnce({ ok: true, data: { pending: cards } });
		const { wrapper } = mountPane();
		await flushPromises();
		api.sendDashboardChat.mockResolvedValueOnce({
			ok: true,
			conversation_id: "conv1",
			typed_rejection: { discarded: [{ token: "tok-early", position: 1 }], skipped: [] },
		});
		await typeAndSend(wrapper, "discard 1");
		expect(wrapper.findAll("button").filter((b) => b.text() === "Approve")).toHaveLength(1);
	});

	it("never waits for a run a typed go-ahead did not start", async () => {
		listPendingConfirmations.mockResolvedValueOnce({ ok: true, data: { pending: cards } });
		const { wrapper } = mountPane();
		await flushPromises();
		api.sendDashboardChat.mockResolvedValueOnce({
			ok: true,
			confirmed: true,
			tokens: ["tok-early", "tok-late"],
			conversation_id: "conv1",
		});
		await typeAndSend(wrapper, "yes");
		expect(wrapper.findAll("button").filter((b) => b.text() === "Approve")).toHaveLength(0);
		// Not busy: the composer takes the next message straight away.
		api.sendDashboardChat.mockClear();
		await typeAndSend(wrapper, "thanks");
		expect(api.sendDashboardChat).toHaveBeenCalledTimes(1);
	});
});

describe("DashboardChatPane requires the pending-card safety attestation", () => {
	it("does not render a raw list item, while it keeps an attested sibling", async () => {
		listPendingConfirmations.mockResolvedValueOnce({
			ok: true,
			data: {
				pending: [
					{ token: "raw", conversation: "conv1", tool: "update_doc" },
					{
						token: "wrong-chat",
						conversation: "conv2",
						tool: "update_doc",
						pending_card_safe: true,
					},
					{
						token: "safe",
						conversation: "conv1",
						tool: "update_doc",
						pending_card_safe: true,
					},
				],
			},
		});
		const { wrapper } = mountPane();
		await flushPromises();
		expect(
			wrapper.findAll("button").filter((button) => button.text() === "Approve")
		).toHaveLength(1);
		await wrapper
			.findAll("button")
			.find((button) => button.text() === "Approve")
			.trigger("click");
		await flushPromises();
		expect(confirmTool).toHaveBeenCalledWith("safe", "conv1");
	});
});

describe("DashboardChatPane pending-card freshness", () => {
	afterEach(() => {
		listPendingConfirmations.mockReset();
		listPendingConfirmations.mockResolvedValue({ ok: true, data: { pending: [] } });
		confirmTool.mockReset();
		dismissTool.mockReset();
	});
	const deferred = () => {
		let resolve;
		const promise = new Promise((done) => {
			resolve = done;
		});
		return { promise, resolve };
	};

	it("does not render a delayed A card after the pane switches to B", async () => {
		let resolveA;
		const delayedA = new Promise((resolve) => {
			resolveA = resolve;
		});
		listPendingConfirmations.mockImplementation((conversation) =>
			conversation === "conv1"
				? delayedA
				: Promise.resolve({ ok: true, data: { pending: [] } })
		);

		const { wrapper } = mountPane();
		await Promise.resolve();
		expect(listPendingConfirmations).toHaveBeenCalledWith("conv1");

		dashboardConversation.slot.value = "conv2";
		await flushPromises();
		expect(listPendingConfirmations).toHaveBeenCalledWith("conv2");

		resolveA({
			ok: true,
			data: {
				pending: [
					{
						token: "only-in-a",
						conversation: "conv1",
						tool: "create_doc",
						pending_card_safe: true,
					},
				],
			},
		});
		await flushPromises();

		expect(
			wrapper.findAll("button").filter((button) => button.text() === "Approve")
		).toHaveLength(0);
		expect(wrapper.text()).not.toContain("only-in-a");
	});

	it("does not accept an old A list after A switches to B and back to A", async () => {
		const oldA = deferred();
		const freshA = deferred();
		let aCalls = 0;
		listPendingConfirmations.mockImplementation((conversation) => {
			if (conversation === "conv1") return ++aCalls === 1 ? oldA.promise : freshA.promise;
			return Promise.resolve({ ok: true, data: { pending: [] } });
		});

		const { wrapper } = mountPane();
		await Promise.resolve();
		dashboardConversation.slot.value = "conv2";
		await flushPromises();
		dashboardConversation.slot.value = "conv1";
		await flushPromises();

		freshA.resolve({
			ok: true,
			data: {
				pending: [
					{
						token: "fresh-a",
						conversation: "conv1",
						tool: "create_doc",
						summary: "Fresh A card",
						pending_card_safe: true,
					},
				],
			},
		});
		await flushPromises();
		expect(wrapper.text()).toContain("Fresh A card");

		oldA.resolve({
			ok: true,
			data: {
				pending: [
					{
						token: "old-a",
						conversation: "conv1",
						tool: "create_doc",
						summary: "Old A card",
						pending_card_safe: true,
					},
				],
			},
		});
		await flushPromises();

		expect(wrapper.text()).toContain("Fresh A card");
		expect(wrapper.text()).not.toContain("Old A card");
		expect(
			wrapper.findAll("button").filter((button) => button.text() === "Approve")
		).toHaveLength(1);
	});

	it("does not let a direct A response change B", async () => {
		const action = deferred();
		listPendingConfirmations.mockImplementation((conversation) =>
			Promise.resolve({
				ok: true,
				data: {
					pending:
						conversation === "conv1"
							? [
									{
										token: "a-token",
										conversation: "conv1",
										tool: "create_doc",
										summary: "A action",
										pending_card_safe: true,
									},
							  ]
							: [
									{
										token: "b-token",
										conversation: "conv2",
										tool: "create_doc",
										summary: "B action",
										pending_card_safe: true,
									},
							  ],
				},
			})
		);
		confirmTool.mockReturnValueOnce(action.promise);
		const { wrapper } = mountPane();
		await flushPromises();
		await wrapper
			.findAll("button")
			.find((button) => button.text() === "Approve")
			.trigger("click");
		expect(confirmTool).toHaveBeenCalledWith("a-token", "conv1");

		dashboardConversation.slot.value = "conv2";
		await flushPromises();
		expect(wrapper.text()).toContain("B action");

		action.resolve({
			ok: false,
			reason_code: "safety_update",
			error: { message: "A was cancelled." },
		});
		await flushPromises();

		expect(wrapper.text()).toContain("B action");
		expect(wrapper.text()).not.toContain("A was cancelled.");
		expect(wrapper.find(".dashboard-safety-update").exists()).toBe(false);
		expect(
			wrapper.findAll("button").filter((button) => button.text() === "Approve")
		).toHaveLength(1);
	});

	it("does not let a direct old A response change a later A view", async () => {
		const action = deferred();
		let aLoads = 0;
		listPendingConfirmations.mockImplementation((conversation) => {
			if (conversation === "conv1") {
				aLoads++;
				return Promise.resolve({
					ok: true,
					data: {
						pending: [
							{
								token: aLoads === 1 ? "old-a-token" : "later-a-token",
								conversation: "conv1",
								tool: "create_doc",
								summary: aLoads === 1 ? "Old A action" : "Later A action",
								pending_card_safe: true,
							},
						],
					},
				});
			}
			return Promise.resolve({
				ok: true,
				data: {
					pending: [
						{
							token: "b-token",
							conversation: "conv2",
							tool: "create_doc",
							summary: "B action",
							pending_card_safe: true,
						},
					],
				},
			});
		});
		confirmTool.mockReturnValueOnce(action.promise);
		const { wrapper } = mountPane();
		await flushPromises();
		await wrapper
			.findAll("button")
			.find((button) => button.text() === "Approve")
			.trigger("click");

		dashboardConversation.slot.value = "conv2";
		await flushPromises();
		dashboardConversation.slot.value = "conv1";
		await flushPromises();
		expect(wrapper.text()).toContain("Later A action");

		action.resolve({
			ok: false,
			reason_code: "safety_update",
			error: { message: "Old A was cancelled." },
		});
		await flushPromises();

		expect(wrapper.text()).toContain("Later A action");
		expect(wrapper.text()).not.toContain("Old A was cancelled.");
		expect(wrapper.find(".dashboard-safety-update").exists()).toBe(false);
		expect(
			wrapper.findAll("button").filter((button) => button.text() === "Approve")
		).toHaveLength(1);
	});

	it.each(["Approve", "Dismiss"])(
		"keeps the current %s card retryable after a concurrent resync without changing another chat",
		async (actionLabel) => {
			vi.useFakeTimers();
			try {
				const firstAction = deferred();
				const retryAction = deferred();
				const token = `keep-${actionLabel.toLowerCase()}`;
				const card = {
					token,
					conversation: "conv1",
					tool: "update_doc",
					summary: `${actionLabel} stays retryable`,
					pending_card_safe: true,
				};
				const sibling = {
					token: `sibling-${actionLabel.toLowerCase()}`,
					conversation: "conv1",
					tool: "update_doc",
					summary: "Valid A sibling",
					pending_card_safe: true,
				};
				const otherChatCard = {
					// Deliberately reuse A's token. A stale response must not touch the
					// current B card even if a server bug ever reuses a token.
					token,
					conversation: "conv2",
					tool: "update_doc",
					summary: "B card stays usable",
					pending_card_safe: true,
				};
				let lists = 0;
				listPendingConfirmations.mockImplementation((conversation) => {
					lists++;
					return Promise.resolve({
						ok: true,
						data: {
							pending:
								conversation === "conv1"
									? [{ ...card }, { ...sibling }]
									: [{ ...otherChatCard }],
						},
					});
				});
				const actionApi = actionLabel === "Approve" ? confirmTool : dismissTool;
				actionApi.mockReset();
				actionApi
					.mockReturnValueOnce(firstAction.promise)
					.mockReturnValueOnce(retryAction.promise);

				const { wrapper, socket } = mountPane();
				await flushPromises();
				await wrapper
					.findAll("button")
					.find((button) => button.text() === actionLabel)
					.trigger("click");
				await flushPromises();

				// A realtime frame schedules a fresh pending-list read while the RPC
				// still owns the old card object. The refresh intentionally replaces it.
				socket.fire({ kind: "tool:start", conversation_id: "conv1", run_id: "run-keep" });
				await vi.advanceTimersByTimeAsync(310);
				await flushPromises();
				expect(lists).toBeGreaterThanOrEqual(2);
				const busyDismiss = wrapper
					.findAllComponents({ name: "Button" })
					.find((button) => button.props("label") === "Dismiss");
				expect(busyDismiss.props("disabled")).toBe(true);
				expect(wrapper.text()).toContain("Valid A sibling");

				firstAction.resolve({ ok: false, reason_code: "busy" });
				await flushPromises();

				const retryDismiss = wrapper
					.findAllComponents({ name: "Button" })
					.find((button) => button.props("label") === "Dismiss");
				expect(retryDismiss.props("disabled")).toBe(false);
				expect(wrapper.text()).toContain(`${actionLabel} stays retryable`);
				await wrapper
					.findAll("button")
					.find((button) => button.text() === actionLabel)
					.trigger("click");
				expect(actionApi).toHaveBeenCalledTimes(2);

				dashboardConversation.slot.value = "conv2";
				await flushPromises();
				expect(wrapper.text()).toContain("B card stays usable");
				const bDismiss = wrapper
					.findAllComponents({ name: "Button" })
					.find((button) => button.props("label") === "Dismiss");
				expect(bDismiss.props("disabled")).toBe(false);

				retryAction.resolve({ ok: false, reason_code: "busy" });
				await flushPromises();
				expect(wrapper.text()).toContain("B card stays usable");
				expect(
					wrapper
						.findAllComponents({ name: "Button" })
						.find((button) => button.props("label") === "Dismiss")
						.props("disabled")
				).toBe(false);
			} finally {
				vi.useRealTimers();
			}
		}
	);
});

describe("DashboardChatPane safety-update receipts", () => {
	afterEach(() => {
		api.getDashboardConversation.mockReset();
		api.getDashboardConversation.mockResolvedValue({ messages: [] });
		listPendingConfirmations.mockReset();
		listPendingConfirmations.mockResolvedValue({ ok: true, data: { pending: [] } });
		confirmTool.mockReset();
		dismissTool.mockReset();
	});

	it("queues each suppressed receipt as a Done-only notice and keeps a valid sibling", async () => {
		api.getDashboardConversation.mockResolvedValue({
			messages: [
				{
					name: "receipt-1",
					role: "tool",
					tool_call_id: "stale-1",
					action_outcome: "cancelled",
					tool_result: {
						reason_code: "safety_update",
						error: { message: "First stale action was cancelled. Nothing ran." },
					},
				},
				{
					name: "receipt-2",
					role: "tool",
					tool_call_id: "stale-2",
					action_outcome: "cancelled",
					tool_result: {
						reason_code: "safety_update",
						error: { message: "Second stale action was cancelled. Nothing ran." },
					},
				},
			],
		});
		listPendingConfirmations.mockResolvedValue({
			ok: true,
			data: {
				pending: [
					{
						token: "stale-1",
						conversation: "conv1",
						tool: "create_doc",
						pending_card_safe: true,
					},
					{
						token: "stale-2",
						conversation: "conv1",
						tool: "create_doc",
						pending_card_safe: true,
					},
					{
						token: "current",
						conversation: "conv1",
						tool: "create_doc",
						pending_card_safe: true,
					},
				],
			},
		});

		const { wrapper } = mountPane();
		await flushPromises();

		const notice = wrapper.find(".dashboard-safety-update");
		expect(notice.attributes("role")).toBe("status");
		expect(notice.text()).toContain("First stale action was cancelled. Nothing ran.");
		expect(notice.findAll("button").map((button) => button.text())).toEqual(["Done"]);
		expect(
			wrapper.findAll("button").filter((button) => button.text() === "Approve")
		).toHaveLength(1);
		expect(wrapper.findAll("button").some((button) => button.text() === "Try again")).toBe(
			false
		);

		await notice.find("button").trigger("click");
		await flushPromises();
		expect(wrapper.find(".dashboard-safety-update").text()).toContain(
			"Second stale action was cancelled. Nothing ran."
		);
		expect(
			wrapper
				.find(".dashboard-safety-update")
				.findAll("button")
				.map((button) => button.text())
		).toEqual(["Done"]);
		expect(
			wrapper.findAll("button").filter((button) => button.text() === "Approve")
		).toHaveLength(1);

		await wrapper.find(".dashboard-safety-update button").trigger("click");
		await flushPromises();
		expect(wrapper.find(".dashboard-safety-update").exists()).toBe(false);
		expect(
			wrapper.findAll("button").filter((button) => button.text() === "Approve")
		).toHaveLength(1);
	});

	for (const [label, action] of [
		["Approve", confirmTool],
		["Dismiss", dismissTool],
	]) {
		it(`${label} settles a direct safety update as Done-only and leaves its safe sibling`, async () => {
			listPendingConfirmations.mockResolvedValue({
				ok: true,
				data: {
					pending: [
						{
							token: "cancelled-direct",
							conversation: "conv1",
							tool: "create_doc",
							created_at: 100,
							pending_card_safe: true,
						},
						{
							token: "safe-sibling",
							conversation: "conv1",
							tool: "create_doc",
							created_at: 200,
							pending_card_safe: true,
						},
					],
				},
			});
			action.mockResolvedValueOnce({
				ok: false,
				reason_code: "safety_update",
				error: { message: "This direct action was cancelled. Nothing ran." },
			});
			toast.error.mockClear();

			const { wrapper } = mountPane();
			await flushPromises();
			await wrapper
				.findAll("button")
				.find((button) => button.text() === label)
				.trigger("click");
			await flushPromises();

			expect(action).toHaveBeenCalledWith("cancelled-direct", "conv1");
			const notice = wrapper.find(".dashboard-safety-update");
			expect(notice.text()).toContain("This direct action was cancelled. Nothing ran.");
			expect(notice.findAll("button").map((button) => button.text())).toEqual(["Done"]);
			expect(
				wrapper.findAll("button").filter((button) => button.text() === "Approve")
			).toHaveLength(1);
			expect(
				wrapper.findAll("button").filter((button) => button.text() === "Dismiss")
			).toHaveLength(1);
			expect(wrapper.findAll("button").some((button) => button.text() === "Try again")).toBe(
				false
			);
			expect(toast.error).not.toHaveBeenCalled();
		});
	}

	it("queues one Done notice when a passive receipt settles an in-flight direct action", async () => {
		const defer = () => {
			let resolve;
			const promise = new Promise((done) => {
				resolve = done;
			});
			return { promise, resolve };
		};
		const transcript = defer();
		const action = defer();
		api.getDashboardConversation.mockReturnValueOnce(transcript.promise);
		listPendingConfirmations.mockResolvedValue({
			ok: true,
			data: {
				pending: [
					{
						token: "cancelled-direct",
						conversation: "conv1",
						tool: "create_doc",
						pending_card_safe: true,
					},
					{
						token: "safe-sibling",
						conversation: "conv1",
						tool: "create_doc",
						pending_card_safe: true,
					},
				],
			},
		});
		confirmTool.mockReturnValueOnce(action.promise);

		const { wrapper } = mountPane();
		await flushPromises();
		await wrapper
			.findAll("button")
			.find((button) => button.text() === "Approve")
			.trigger("click");

		transcript.resolve({
			messages: [
				{
					role: "tool",
					tool_call_id: "cancelled-direct",
					action_outcome: "cancelled",
					tool_result: {
						reason_code: "safety_update",
						error: { message: "This action was cancelled." },
					},
				},
			],
		});
		await flushPromises();
		expect(wrapper.find(".dashboard-safety-update").text()).toContain(
			"This action was cancelled."
		);

		action.resolve({
			ok: false,
			reason_code: "safety_update",
			error: { message: "This action was cancelled." },
		});
		await flushPromises();
		await wrapper.find(".dashboard-safety-update button").trigger("click");
		await flushPromises();

		expect(wrapper.find(".dashboard-safety-update").exists()).toBe(false);
		expect(
			wrapper.findAll("button").filter((button) => button.text() === "Approve")
		).toHaveLength(1);
	});
});

// D3: the pane's Approve/Dismiss used to always show one generic "may have
// expired" toast on any ok:false besides a storage blip. Now that cards carry
// a reason_code (stale/target_missing/tampered/unverifiable, busy, …), reuse
// the SPA's chatCardActions mapping so the words - and the keep-vs-drop
// decision - match ChatView's, instead of a second, cruder copy here.
describe("DashboardChatPane shows the specific refusal reason (D3)", () => {
	const cards = [
		{ token: "tok1", conversation: "conv1", tool: "update_doc", pending_card_safe: true },
	];

	it("settles a card as Failed with its specific reason, not the opaque guess", async () => {
		listPendingConfirmations.mockResolvedValueOnce({ ok: true, data: { pending: cards } });
		confirmTool.mockResolvedValueOnce({
			ok: false,
			reason_code: "stale",
			pa_status: "Failed",
			error: { type: "InvalidConfirmation" },
		});
		const { wrapper } = mountPane();
		await flushPromises();
		const approve = wrapper.findAll("button").find((b) => b.text() === "Approve");
		await approve.trigger("click");
		await flushPromises();
		expect(toast.error).toHaveBeenCalledWith(expect.stringContaining("record changed"));
		expect(wrapper.findAll("button").filter((b) => b.text() === "Approve")).toHaveLength(0);
	});

	it("keeps a busy card on screen and says so, instead of dropping it", async () => {
		listPendingConfirmations.mockResolvedValueOnce({ ok: true, data: { pending: cards } });
		confirmTool.mockResolvedValueOnce({ ok: false, reason_code: "busy" });
		const { wrapper } = mountPane();
		await flushPromises();
		const approve = wrapper.findAll("button").find((b) => b.text() === "Approve");
		await approve.trigger("click");
		await flushPromises();
		expect(toast.error).toHaveBeenCalledWith(
			"This action is being handled right now. Try again in a moment."
		);
		expect(wrapper.findAll("button").filter((b) => b.text() === "Approve")).toHaveLength(1);
	});

	it("dismiss shows the specific reason too", async () => {
		listPendingConfirmations.mockResolvedValueOnce({ ok: true, data: { pending: cards } });
		dismissTool.mockResolvedValueOnce({ ok: false, reason_code: "executing" });
		const { wrapper } = mountPane();
		await flushPromises();
		const dismiss = wrapper.findAll("button").find((b) => b.text() === "Dismiss");
		await dismiss.trigger("click");
		await flushPromises();
		expect(toast.error).toHaveBeenCalledWith("This action is already running.");
		expect(wrapper.findAll("button").filter((b) => b.text() === "Dismiss")).toHaveLength(1);
	});
});

describe("DashboardChatPane Retry on a failed reply", () => {
	const EMPTY_REPLY = "⚠️ Agent couldn't generate a response. Please try again.";
	const LATEST_ONLY = { ok: false, reason: "Only the latest reply can be retried." };
	const failed = (error = EMPTY_REPLY, after = []) => ({
		conversation: { name: "conv1" },
		messages: [
			{ name: "m1", role: "user", content: "Build me a dashboard" },
			{ name: "m2", role: "assistant", content: "", error },
			...after,
		],
	});
	const retryButton = (wrapper) =>
		wrapper.findAll("button").find((b) => /^(Retry|Try again)/.test(b.text()));
	const deferred = () => {
		let resolve, reject;
		const promise = new Promise((res, rej) => ((resolve = res), (reject = rej)));
		return { promise, resolve, reject };
	};
	// A frame of this chat: the retry's own run is r2 and its new placeholder m3; the
	// failed turn is r1 with the failed reply m2.
	const fire = (socket, kind, extra = {}) =>
		socket.fire({ kind, conversation_id: "conv1", ...extra });

	async function mountFailed(transcript = failed(), options) {
		api.getDashboardConversation.mockResolvedValue(transcript);
		const mountedPane = mountPane(options);
		await flushPromises();
		return mountedPane;
	}
	// Fake timers: flushPromises would wait on a faked timer, so time is advanced instead.
	async function mountWithFakeTimers(options) {
		vi.useFakeTimers();
		api.getDashboardConversation.mockResolvedValue(failed());
		const mountedPane = mountPane(options);
		await vi.advanceTimersByTimeAsync(10);
		return mountedPane;
	}
	// Click Retry with the request held open; returns the pane and the open request.
	async function retryInFlight(transcript) {
		const pending = deferred();
		retryMessage.mockReturnValueOnce(pending.promise);
		const pane = await mountFailed(transcript);
		await retryButton(pane.wrapper).trigger("click");
		return { ...pane, pending };
	}

	beforeEach(() => {
		retryMessage.mockReset();
		retryMessage.mockResolvedValue({ ok: true, run_id: "r2" });
		toast.error.mockClear();
	});
	afterEach(() => {
		vi.useRealTimers();
		api.getDashboardConversation.mockReset();
		api.getDashboardConversation.mockResolvedValue({ messages: [] });
		getConversationContext.mockReset();
		getConversationContext.mockResolvedValue(null);
		brand.name = "Jarvis";
	});

	it("retries an empty reply through the chat retry API", async () => {
		const { wrapper } = await mountFailed();
		expect(wrapper.find("[data-reply-error]").text()).toContain("Jarvis sent an empty reply");
		await retryButton(wrapper).trigger("click");
		await flushPromises();
		expect(retryMessage).toHaveBeenCalledWith("m2");
		// The retried run is in progress: the button stays, disabled, and says so.
		expect(retryButton(wrapper).text()).toBe("Retrying…");
		expect(retryButton(wrapper).attributes("disabled")).toBeDefined();
	});

	it("is disabled while the retry request is in flight, and ignores a second click", async () => {
		const { wrapper, pending } = await retryInFlight();
		await flushPromises();
		expect(retryButton(wrapper).text()).toBe("Retrying…");
		expect(retryButton(wrapper).attributes("disabled")).toBeDefined();
		// The function checks too, not only the disabled button.
		const button = wrapper
			.findAllComponents({ name: "Button" })
			.find((b) => /^(Retry|Try again)/.test(b.text()));
		button.vm.$emit("click");
		expect(retryMessage).toHaveBeenCalledTimes(1);
		pending.resolve({ ok: true, run_id: "r2" });
		await flushPromises();
	});

	it("shows a refusal or an error, escaped, and offers Retry again", async () => {
		for (const [label, settle, toastText] of [
			["refusal", (p) => p.resolve(LATEST_ONLY), "Only the latest reply can be retried."],
			[
				"unknown code",
				(p) => p.resolve({ ok: false, reason: "unknown_future_code" }),
				"Couldn&#39;t retry that.",
			],
			[
				"maintenance",
				(p) => p.resolve({ ok: false, reason: "maintenance" }),
				"Jarvis is temporarily unavailable for maintenance. Try again shortly.",
			],
			[
				"error: never the raw exception text",
				(p) => p.reject(new Error("Network down")),
				"Couldn&#39;t retry that. Try again in a moment.",
			],
			[
				"offline: plain sentence, not Failed to fetch",
				(p) => p.reject(new TypeError("Failed to fetch")),
				"Couldn&#39;t retry that. Jarvis could not reach the server. Check your internet connection and try again.",
			],
			[
				"markup only in an error: its own sentence",
				(p) => p.reject(new Error("<img src=x onerror=1>")),
				"Couldn&#39;t retry that. Try again in a moment.",
			],
			[
				"markup beside text in an error",
				(p) =>
					p.reject(
						Object.assign(new Error("x"), {
							messages: ["Rate <b>limit</b> hit: a < b"],
						})
					),
				"Couldn&#39;t retry that: Rate limit hit: a &lt; b. Try again.",
			],
		]) {
			toast.error.mockClear();
			const { wrapper, pending } = await retryInFlight();
			settle(pending);
			await flushPromises();
			expect(toast.error, label).toHaveBeenCalledWith(toastText);
			expect(retryButton(wrapper).text(), label).toBe("Try again");
			expect(retryButton(wrapper).attributes("disabled"), label).toBeUndefined();
		}
	});

	it("escapes the whole refusal message, the agent name too", async () => {
		brand.name = "<img src=x onerror=1>";
		const { wrapper, pending } = await retryInFlight();
		pending.resolve({ ok: false, reason: "usage_limit" });
		await flushPromises();
		const [message] = toast.error.mock.calls.at(-1);
		expect(message).not.toContain("<img");
		expect(message).toContain("&lt;img src=x onerror=1&gt;");
		expect(wrapper.exists()).toBe(true);
	});

	it("offers Retry again when the retried run fails, also before the request returns", async () => {
		for (const early of [false, true]) {
			const { wrapper, socket, pending } = await retryInFlight();
			if (early) fire(socket, "run:error", { message_id: "m3", run_id: "r2" });
			pending.resolve({ ok: true, run_id: "r2" });
			await flushPromises();
			if (!early) {
				expect(retryButton(wrapper).text()).toBe("Retrying…");
				fire(socket, "run:error", { message_id: "m3", run_id: "r2", code: "empty-reply" });
				await flushPromises();
			}
			expect(retryButton(wrapper).text(), `early=${early}`).toBe("Try again");
		}
	});

	it("ignores the failed turn's re-published terminal, also after the retry's run:start", async () => {
		// Finalize re-publishes the failed turn's terminal (same message, its own run).
		for (const kind of ["run:error", "run:end"]) {
			const { wrapper, socket, pending } = await retryInFlight();
			fire(socket, kind, { message_id: "m2", run_id: "r1" });
			pending.resolve({ ok: true, run_id: "r2" });
			await flushPromises();
			expect(retryButton(wrapper).text(), `${kind} before the response`).toBe("Retrying…");
			fire(socket, kind, { message_id: "m9", run_id: "r1" });
			await flushPromises();
			expect(retryButton(wrapper).text(), `${kind} of another run`).toBe("Retrying…");
			fire(socket, "run:start", { run_id: "r2" });
			fire(socket, kind, { message_id: "m2", run_id: "r1" });
			await flushPromises();
			expect(retryButton(wrapper).text(), `${kind} after run:start`).toBe("Retrying…");
			fire(socket, kind, { message_id: "m3", run_id: "r2" });
			await flushPromises();
			expect(retryButton(wrapper).text(), `${kind} of the retry`).toBe("Try again");
		}
	});

	it("keeps the failed reply fenced during a later send", async () => {
		const { wrapper, socket, pending } = await retryInFlight();
		pending.resolve({ ok: true, run_id: "r2" });
		await flushPromises();
		fire(socket, "run:error", { message_id: "m3", run_id: "r2" }); // the retry ends
		await flushPromises();
		api.sendDashboardChat.mockResolvedValueOnce({
			ok: true,
			conversation_id: "conv1",
			run_id: "s1",
		});
		const box = wrapper.find("textarea");
		await box.setValue("Monthly sales");
		await box.trigger("keydown", { key: "Enter" });
		await flushPromises();
		fire(socket, "run:error", { message_id: "m2", run_id: "r1" }); // a late re-publish
		await flushPromises();
		expect(wrapper.find('[aria-live="polite"]').exists(), "the send still runs").toBe(true);
	});

	it("lets another run end the run once the retry has ended", async () => {
		const { wrapper, socket, pending } = await retryInFlight();
		fire(socket, "run:error", { message_id: "m3", run_id: "r2" }); // before the response
		pending.resolve({ ok: true, run_id: "r2" });
		await flushPromises();
		fire(socket, "run:start", { run_id: "t2" }); // another tab
		await flushPromises();
		expect(retryButton(wrapper).text()).toBe("Retrying…");
		fire(socket, "run:end", { message_id: "m5", run_id: "t2" });
		await flushPromises();
		expect(retryButton(wrapper).text()).toBe("Try again");
	});

	it("ends the retry on a terminal that does not name the run", async () => {
		// Turn recovery publishes run_id "recovered"; stale_scan publishes none.
		for (const runId of ["recovered", undefined]) {
			const { wrapper, socket, pending } = await retryInFlight();
			pending.resolve({ ok: true, run_id: "r2" });
			await flushPromises();
			fire(socket, "run:error", { message_id: "m3", run_id: runId });
			await flushPromises();
			expect(retryButton(wrapper).text(), String(runId)).toBe("Try again");
		}
	});

	it("treats any frame of the retry's run as its start, when run:start was lost", async () => {
		const { wrapper, socket, pending } = await retryInFlight();
		pending.resolve({ ok: true, run_id: "r2" });
		await flushPromises();
		fire(socket, "tool:start", { run_id: "r2", tool_call_id: "t1", tool_name: "run_query" });
		fire(socket, "run:end", { message_id: "m7", run_id: "other" });
		await flushPromises();
		expect(retryButton(wrapper).text(), "no longer fenced as another run").toBe("Try again");
	});

	it("takes the terminal of a second retry as its own, not as another run's", async () => {
		// The second retry's id is not known before its response; the first one's is stale.
		const { wrapper, socket } = await mountWithFakeTimers();
		await retryButton(wrapper).trigger("click");
		await vi.advanceTimersByTimeAsync(10);
		api.getDashboardConversation.mockResolvedValue(
			failed(EMPTY_REPLY, [
				{ name: "m3", role: "assistant", content: "", error: EMPTY_REPLY },
			])
		);
		fire(socket, "run:error", { message_id: "m3", run_id: "r2" });
		await vi.advanceTimersByTimeAsync(400);
		const pending = deferred();
		retryMessage.mockReturnValueOnce(pending.promise);
		await retryButton(wrapper).trigger("click");
		fire(socket, "run:error", { message_id: "m4", run_id: "r3" });
		pending.resolve({ ok: true, run_id: "r3" });
		await vi.advanceTimersByTimeAsync(10);
		expect(retryButton(wrapper).text()).toBe("Try again");
	});

	it("never ends a run that started while a refused or failed retry was in flight", async () => {
		for (const settle of [
			(p) =>
				p.resolve({
					ok: false,
					reason: "A reply is already in progress. Wait for it to finish.",
				}),
			(p) => p.reject(new Error("Network down")),
		]) {
			const { wrapper, socket, pending } = await retryInFlight();
			fire(socket, "run:start", { run_id: "other" });
			settle(pending);
			await flushPromises();
			expect(retryButton(wrapper).text(), "the other run is still live").toBe("Retrying…");
		}
	});

	it("never ends a send that started while the retry request was in flight", async () => {
		for (const settle of [
			(p) => p.resolve({ ok: false, reason: "Only the latest reply can be retried." }),
			(p) => p.reject(new Error("down")),
		]) {
			const pending = deferred();
			retryMessage.mockReturnValueOnce(pending.promise);
			const { wrapper, socket } = await mountFailed();
			await retryButton(wrapper).trigger("click");
			// The retried run fails at once, so the composer is free for a send.
			socket.fire({
				kind: "run:error",
				conversation_id: "conv1",
				message_id: "m3",
				run_id: "r2",
			});
			await flushPromises();
			api.sendDashboardChat.mockResolvedValueOnce({
				ok: true,
				conversation_id: "conv1",
				run_id: "s1",
			});
			const box = wrapper.find("textarea");
			await box.setValue("Monthly sales");
			await box.trigger("keydown", { key: "Enter" });
			await flushPromises();
			settle(pending);
			await flushPromises();
			expect(wrapper.find('[aria-live="polite"]').exists(), "the send still runs").toBe(
				true
			);
		}
	});

	// Production then writes a visible cancelled row (the refetch shows it); this pins
	// the moment before it: the run state ends at once.
	it("ends the run when the queued retry is cancelled", async () => {
		const { wrapper, socket, pending } = await retryInFlight();
		pending.resolve({ ok: true, run_id: "r2" });
		await flushPromises();
		fire(socket, "turn:cancelled", { run_id: "other" });
		await flushPromises();
		expect(retryButton(wrapper).text()).toBe("Retrying…");
		fire(socket, "turn:cancelled", { run_id: "r2" });
		await flushPromises();
		expect(retryButton(wrapper).text()).toBe("Try again");
	});

	it("does nothing for a pane unmounted while the retry request was in flight", async () => {
		for (const settle of [(p) => p.resolve(LATEST_ONLY), (p) => p.reject(new Error("down"))]) {
			const pending = deferred();
			retryMessage.mockReturnValueOnce(pending.promise);
			const { wrapper } = await mountWithFakeTimers();
			await retryButton(wrapper).trigger("click");
			mounted.pop().unmount();
			toast.error.mockClear();
			settle(pending);
			api.getDashboardConversation.mockClear();
			await vi.advanceTimersByTimeAsync(1000);
			expect(api.getDashboardConversation).not.toHaveBeenCalled();
			expect(toast.error).not.toHaveBeenCalled();
			expect(vi.getTimerCount()).toBe(0);
		}
	});

	it("is disabled while the chat is compacting", async () => {
		getConversationContext.mockResolvedValue({ fresh: true, compacting: true });
		const { wrapper } = await mountFailed();
		expect(retryButton(wrapper).attributes("disabled")).toBeDefined();
	});

	it("refetches the chat after a refusal, so a stale Retry goes away", async () => {
		retryMessage.mockResolvedValueOnce(LATEST_ONLY);
		const { wrapper } = await mountWithFakeTimers();
		api.getDashboardConversation.mockClear();
		await retryButton(wrapper).trigger("click");
		await vi.advanceTimersByTimeAsync(310);
		expect(api.getDashboardConversation).toHaveBeenCalledTimes(1);
	});

	it("leaves a chat the user has since left alone, after a refusal or an error", async () => {
		for (const settle of [(p) => p.resolve(LATEST_ONLY), (p) => p.reject(new Error("down"))]) {
			toast.error.mockClear();
			const { wrapper, pending } = await retryInFlight();
			wrapper.vm.resetChat();
			settle(pending);
			await flushPromises();
			expect(toast.error).not.toHaveBeenCalled();
		}
	});

	it("offers no Retry for a cause a retry cannot fix", async () => {
		const { wrapper } = await mountFailed(failed("401 Unauthorized"));
		expect(wrapper.find("[data-reply-error]").exists()).toBe(true);
		expect(retryButton(wrapper)).toBeUndefined();
	});

	it("offers no Retry once another message follows the failed reply", async () => {
		const { wrapper } = await mountFailed(
			failed(EMPTY_REPLY, [{ name: "m3", role: "user", content: "Try a bar chart" }])
		);
		expect(retryButton(wrapper)).toBeUndefined();
	});

	it("offers no Retry when a blank reply the server counts follows the error", async () => {
		const { wrapper } = await mountFailed(
			failed(EMPTY_REPLY, [{ name: "m3", role: "assistant", content: "", streaming: 1 }])
		);
		expect(retryButton(wrapper)).toBeUndefined();
	});

	it("still offers Retry this step above a macro's closing message", async () => {
		const closing = {
			name: "m3",
			role: "assistant",
			content: "Macro failed. Step 1 failed.",
			ref_doctype: "Jarvis Macro Run",
		};
		const { wrapper } = await mountFailed(failed(EMPTY_REPLY, [closing]));
		expect(retryButton(wrapper).text()).toBe("Retry step");
	});

	// The ladder ends the run only on a settled reply, and the transcript's run state is
	// not applied while the retry is pending: the failed reply it replaces is not one.
	it("without a socket, waits for a reply newer than the retried error", async () => {
		const transcript = failed();
		const { wrapper } = await mountWithFakeTimers({ socket: null });
		await retryButton(wrapper).trigger("click");
		await vi.advanceTimersByTimeAsync(3100);
		expect(wrapper.emitted("activity")).toBeUndefined();
		expect(retryButton(wrapper).text()).toBe("Retrying…");
		api.getDashboardConversation.mockResolvedValue({
			...transcript,
			messages: [
				...transcript.messages,
				{ name: "m3", role: "assistant", content: "Done." },
			],
		});
		await vi.advanceTimersByTimeAsync(5000);
		expect(wrapper.emitted("activity")).toBeDefined();
	});

	it("without a socket, a refused retry stops its refetch ladder", async () => {
		retryMessage.mockResolvedValueOnce(LATEST_ONLY);
		const { wrapper } = await mountWithFakeTimers({ socket: null });
		await retryButton(wrapper).trigger("click");
		await vi.advanceTimersByTimeAsync(400); // the refusal's own refetch
		api.getDashboardConversation.mockClear();
		await vi.advanceTimersByTimeAsync(61000);
		expect(api.getDashboardConversation).not.toHaveBeenCalled();
	});
});

describe("DashboardChatPane send", () => {
	afterEach(() => {
		brand.name = "Jarvis";
		api.sendDashboardChat.mockReset();
		api.sendDashboardChat.mockResolvedValue({ ok: true, conversation_id: "conv1" });
	});

	async function send(wrapper, text = "Monthly sales") {
		const box = wrapper.find("textarea");
		await box.setValue(text);
		await box.trigger("keydown", { key: "Enter" });
		await flushPromises();
	}
	const running = (wrapper) => wrapper.find('[aria-live="polite"]').exists();

	it("shows the run as started, and ends it when its queued turn is cancelled", async () => {
		api.sendDashboardChat.mockResolvedValueOnce({
			ok: true,
			conversation_id: "conv1",
			run_id: "s1",
		});
		const { wrapper, socket } = mountPane();
		await flushPromises();
		await send(wrapper);
		expect(running(wrapper)).toBe(true);
		socket.fire({ kind: "turn:cancelled", conversation_id: "conv1", run_id: "s1" });
		await flushPromises();
		expect(running(wrapper)).toBe(false);
	});

	it("takes any run's terminal as the end of the run when no retry is pending", async () => {
		api.sendDashboardChat.mockResolvedValueOnce({
			ok: true,
			conversation_id: "conv1",
			run_id: "s1",
		});
		const { wrapper, socket } = mountPane();
		await flushPromises();
		await send(wrapper);
		socket.fire({ kind: "run:end", conversation_id: "conv1", run_id: "other" });
		await flushPromises();
		expect(running(wrapper)).toBe(false);
	});

	it("escapes the whole refusal message, the agent name too", async () => {
		brand.name = "<img src=x onerror=1>";
		toast.error.mockClear();
		api.sendDashboardChat.mockResolvedValueOnce({ ok: false, reason: "usage_limit" });
		const { wrapper } = mountPane();
		await flushPromises();
		await send(wrapper);
		const [message] = toast.error.mock.calls.at(-1);
		expect(message).not.toContain("<img");
		expect(message).toContain("&lt;img src=x onerror=1&gt;");
	});

	it("does not let a delayed A send start a run in B", async () => {
		let resolve;
		const pending = new Promise((done) => {
			resolve = done;
		});
		api.sendDashboardChat.mockReturnValueOnce(pending);
		const { wrapper } = mountPane();
		await flushPromises();
		await send(wrapper, "A-only request");
		expect(api.sendDashboardChat.mock.calls[0].slice(0, 2)).toEqual([
			"conv1",
			"A-only request",
		]);

		dashboardConversation.slot.value = "conv2";
		await flushPromises();
		resolve({ ok: true, conversation_id: "conv1", run_id: "a-run" });
		await flushPromises();

		expect(dashboardConversation.slot.value).toBe("conv2");
		expect(wrapper.text()).not.toContain("A-only request");
		expect(running(wrapper)).toBe(false);
	});

	it("does not let an in-flight A no-socket ladder emit activity in B", async () => {
		vi.useFakeTimers();
		let resolveOldA;
		const oldA = new Promise((done) => {
			resolveOldA = done;
		});
		let aLoads = 0;
		api.getDashboardConversation.mockImplementation((conversation) => {
			if (conversation === "conv1" && ++aLoads === 2) return oldA;
			return Promise.resolve({
				messages:
					conversation === "conv2"
						? [{ name: "b-done", role: "assistant", content: "B only" }]
						: [],
			});
		});
		api.sendDashboardChat.mockResolvedValueOnce({
			ok: true,
			conversation_id: "conv1",
			run_id: "a-run",
		});
		try {
			const { wrapper } = mountPane({ socket: null });
			await vi.advanceTimersByTimeAsync(10);
			const box = wrapper.find("textarea");
			await box.setValue("start A");
			await box.trigger("keydown", { key: "Enter" });
			await vi.advanceTimersByTimeAsync(10);

			await vi.advanceTimersByTimeAsync(3000);
			expect(aLoads).toBe(2);
			dashboardConversation.slot.value = "conv2";
			await vi.advanceTimersByTimeAsync(10);
			resolveOldA({ messages: [{ name: "a-done", role: "assistant", content: "A only" }] });
			await vi.advanceTimersByTimeAsync(10);

			expect(wrapper.text()).toContain("B only");
			expect(wrapper.text()).not.toContain("A only");
			expect(wrapper.emitted("activity")).toBeUndefined();
		} finally {
			vi.useRealTimers();
			api.getDashboardConversation.mockReset();
			api.getDashboardConversation.mockResolvedValue({ messages: [] });
		}
	});
});

describe("DashboardChatPane draft cards go to the full chat (jarvis_draft_cards)", () => {
	const item = (over) => ({
		token: "tok",
		conversation: "conv1",
		tool: "create_doc",
		summary: "create_doc doctype=Timesheet",
		preview: { would: { doctype: "Timesheet" } },
		pending_card_safe: true,
		...over,
	});
	const draftCard = {
		kind: "create",
		draft: { verb: "create", doctype: "Timesheet", title: "New Timesheet", values: {} },
	};
	const buttons = (wrapper) => wrapper.findAll("button").map((b) => b.text());
	async function mountWith(items) {
		listPendingConfirmations.mockResolvedValue({ ok: true, data: { pending: items } });
		const { wrapper } = mountPane();
		await flushPromises();
		return wrapper;
	}
	afterEach(() => {
		listPendingConfirmations.mockReset();
		listPendingConfirmations.mockResolvedValue({ ok: true, data: { pending: [] } });
		vi.restoreAllMocks();
	});

	// Break: a draft is approved or dismissed here without its contents being shown (the blind
	// Confirm this task removes), or it shows the raw tool name / the generic "Create Timesheet".
	it("a draft item shows its title and one Review in full chat button, no Approve, no Dismiss", async () => {
		const wrapper = await mountWith([
			item({ preview: { would: { doctype: "Timesheet" }, card: draftCard } }),
		]);
		expect(wrapper.text()).toContain("Draft: New Timesheet");
		expect(wrapper.text()).not.toContain("create_doc");
		expect(wrapper.text()).not.toContain("Create Timesheet");
		expect(buttons(wrapper)).not.toContain("Approve");
		expect(buttons(wrapper)).not.toContain("Dismiss");
		expect(buttons(wrapper).filter((b) => b === "Review in full chat")).toHaveLength(1);
	});

	// Break: the click replaces the dashboard being built (router.push) instead of opening the
	// conversation in a new tab, or opens the wrong conversation, or opens without noopener.
	it("Review in full chat opens that conversation in a new tab and does not navigate here", async () => {
		const open = vi.spyOn(window, "open").mockReturnValue(null);
		routerPush.mockClear();
		const wrapper = await mountWith([
			item({ conversation: "conv1", preview: { card: draftCard } }),
		]);
		await wrapper
			.findAll("button")
			.find((b) => b.text() === "Review in full chat")
			.trigger("click");
		expect(open).toHaveBeenCalledTimes(1);
		expect(open).toHaveBeenCalledWith("/jarvis/c/conv1", "_blank", "noopener,noreferrer");
		expect(routerPush).not.toHaveBeenCalled();
		expect(confirmTool).not.toHaveBeenCalled();
	});

	// Break: a draft that arrives while the pane is open (the realtime path: a frame, the debounced
	// refresh, the pending list) is drawn as an ordinary card with Approve, or not drawn at all.
	it("a draft that arrives by a realtime frame shows as a draft after the debounced refresh", async () => {
		vi.useFakeTimers();
		try {
			listPendingConfirmations.mockResolvedValue({ ok: true, data: { pending: [] } });
			const { wrapper, socket } = mountPane();
			await vi.advanceTimersByTimeAsync(10);
			expect(buttons(wrapper)).not.toContain("Review in full chat");
			listPendingConfirmations.mockResolvedValue({
				ok: true,
				data: {
					pending: [
						item({ preview: { would: { doctype: "Timesheet" }, card: draftCard } }),
					],
				},
			});
			socket.fire({ kind: "action:pending", conversation: "conv1" });
			// the refresh is debounced: nothing yet
			await vi.advanceTimersByTimeAsync(100);
			expect(buttons(wrapper)).not.toContain("Review in full chat");
			await vi.advanceTimersByTimeAsync(300);
			expect(wrapper.text()).toContain("Draft: New Timesheet");
			expect(buttons(wrapper).filter((b) => b === "Review in full chat")).toHaveLength(1);
			expect(buttons(wrapper)).not.toContain("Approve");
		} finally {
			vi.useRealTimers();
		}
	});

	// Break: a card that is not a draft changes: a sensitive card (risk), a plain gated card, an
	// unreadable draft handled wrongly, or the flag-off look.
	it("a sensitive card and an ordinary item keep Approve and Dismiss; an unreadable draft does not", async () => {
		const wrapper = await mountWith([
			item({ token: "s", created_at: 1, preview: { card: { risk: "sensitive" } } }),
			item({ token: "p", created_at: 2, summary: "create_doc doctype=ToDo", preview: {} }),
			item({ token: "u", created_at: 3, preview: { card: { draft: "junk" } } }),
		]);
		expect(buttons(wrapper).filter((b) => b === "Approve")).toHaveLength(2);
		expect(buttons(wrapper).filter((b) => b === "Dismiss")).toHaveLength(2);
		expect(buttons(wrapper).filter((b) => b === "Review in full chat")).toHaveLength(1);
		// the bare fallback reads as a line, not "Draft: Draft"
		expect(wrapper.text()).toContain("Draft to review");
		expect(wrapper.text()).not.toContain("Draft: Draft");
	});

	// Break: the draft branch swallows a sibling ordinary card's buttons (the v-if / v-else pair
	// is wrong inside the loop), or Approve on it confirms the draft's token.
	it("an ordinary card next to a draft still has its own Approve", async () => {
		const wrapper = await mountWith([
			item({ token: "d", created_at: 1, preview: { card: draftCard } }),
			item({ token: "p", created_at: 2, preview: {} }),
		]);
		expect(buttons(wrapper).filter((b) => b === "Approve")).toHaveLength(1);
		await wrapper
			.findAll("button")
			.find((b) => b.text() === "Approve")
			.trigger("click");
		await flushPromises();
		expect(confirmTool).toHaveBeenCalledWith("p", "conv1");
	});
});
