import { mount, flushPromises } from "@vue/test-utils";
import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";

// One inbox: held File Box writes, chat cards and wiki notes are rows in the rail's
// "Needs your decision" group and open their detail in the right pane.
const probe = vi.hoisted(() => ({
	mounts: [],
	refreshes: [],
	updates: 0,
	docmetaIds: [],
	later: null,
}));
const toast = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn(), warning: vi.fn() }));

vi.mock("vue-router", async () => {
	const { reactive } = await import("vue");
	const route = reactive({ name: "ApprovalsList", params: {}, query: {} });
	const router = {
		replace: vi.fn((to) => {
			if (to.name) {
				route.name = to.name;
				route.params = to.params || {};
			}
			route.query = { ...(to.query || {}) };
		}),
		push: vi.fn(),
	};
	return { useRoute: () => route, useRouter: () => router };
});
vi.mock("@vueuse/core", async (importOriginal) => {
	const actual = await importOriginal();
	const { ref } = await import("vue");
	return { ...actual, useStorage: (_key, initial) => ref(initial) };
});
vi.mock("frappe-ui", async () => ({
	dayjsLocal: (await import("dayjs")).default,
	Autocomplete: {
		props: ["options"],
		template:
			'<div class="reviewer-options"><span v-for="o in options" :key="o.value">{{ o.label }}</span></div>',
	},
	Badge: { props: ["label", "theme"], template: '<span class="badge">{{ label }}</span>' },
	Breadcrumbs: { props: ["items"], template: "<nav/>" },
	Button: {
		props: ["label", "disabled", "loading", "tooltip"],
		emits: ["click"],
		template:
			'<button :disabled="disabled" :data-tip="tooltip" @click="$emit(\'click\')">{{ label }}</button>',
	},
	FeatherIcon: { template: "<i/>" },
	FormControl: {
		props: ["modelValue", "type", "options", "placeholder"],
		emits: ["update:modelValue"],
		template: `<select v-if="type === 'select'" :value="modelValue" @change="$emit('update:modelValue', $event.target.value)"><option v-for="o in options" :key="o.value" :value="o.value">{{ o.label }}</option></select><input v-else :placeholder="placeholder" :value="modelValue" @input="$emit('update:modelValue', $event.target.value)" />`,
	},
	Popover: {
		template:
			'<div><slot name="target" :togglePopover="() => {}" /><slot name="body" /></div>',
	},
	Tooltip: { template: "<span><slot/></span>" },
	toast,
	call: vi.fn(),
}));
vi.mock("@/api", () => ({
	listApprovalsPage: vi.fn(),
	listWikiWriteProposals: vi.fn(),
	decideApproval: vi.fn(),
	dismissApproval: vi.fn(),
	restoreApproval: vi.fn(),
	approveWikiWrite: vi.fn(),
	rejectWikiWrite: vi.fn(),
	retryWikiWrite: vi.fn(),
	listShareableUsers: vi.fn(async () => []),
	listApprovalReviewers: vi.fn(async () => []),
	getListFilterSchema: vi.fn(),
	getListFilterCapabilities: vi.fn(),
}));
vi.mock("@/api/approvals", () => ({
	getApproval: vi.fn(),
	listPendingActionsLane: vi.fn(),
	getApprovalCard: vi.fn(async () => ({ ok: true, data: null })),
}));
vi.mock("@/components/approvals/RoutineApprovalCard.vue", () => ({
	default: {
		props: ["card"],
		emits: ["decided"],
		template:
			'<div class="routine-card"><span class="who">{{ card.request }}</span><button class="routine-decide" @click="$emit(\'decided\', { approve: true })">answer</button></div>',
	},
}));
const shell = vi.hoisted(() => ({ store: null, refresh: vi.fn() }));
const refreshApprovalsCount = shell.refresh;
vi.mock("@/stores/shell", async () => {
	const { reactive } = await import("vue");
	shell.store = reactive({ approvalsCount: 0, refreshApprovalsCount: shell.refresh });
	return { useShellStore: () => shell.store };
});
vi.mock("@/data/session", () => ({ session: { user: "me@example.com" } }));
vi.mock("@/utils/datetime", () => ({ timeAgo: () => "5 minutes ago", exactDate: () => "" }));
vi.mock("@/composables/useDocmeta", () => ({
	useDocmeta: (_doctype, id) => {
		probe.docmetaIds.push(id);
		return { meta: null, reload: vi.fn(), toggleShare: vi.fn() };
	},
}));
vi.mock("@/components/LayoutHeader.vue", () => ({
	default: { template: '<header><slot name="left-header" /></header>' },
}));
vi.mock("@/components/JvSpinner.vue", () => ({
	default: { template: '<span class="spinner"/>' },
}));
vi.mock("@/components/doc/DocSection.vue", () => ({
	default: { props: ["label"], template: '<section :data-label="label"><slot/></section>' },
}));
vi.mock("@/components/doc/DocMetaPanel.vue", () => ({ default: { template: "<div/>" } }));
vi.mock("@/components/doc/CommentsSection.vue", () => ({ default: { template: "<div/>" } }));

// The held/chat detail stubs record every mount (a new selection must mount a fresh
// one) and every refresh the board asks for. "decide later" keeps the board's
// callback to answer after a switch unmounted the stub. The wiki detail is real.
function detailStub(kind, cls) {
	return async () => {
		const { onMounted, onUpdated } = await import("vue");
		return {
			default: {
				props: ["name", "onDecided", "onChanged", "onKind", "showFileName"],
				setup(props, { expose }) {
					onMounted(() => probe.mounts.push(kind + ":" + props.name));
					onUpdated(() => probe.updates++);
					expose({ refresh: () => probe.refreshes.push(kind + ":" + props.name) });
					// read at call time, as the details do: after the unmount
					return { later: () => (probe.later = (res) => props.onDecided(res)) };
				},
				template: `<div class="${cls}" :data-file-name="showFileName"><span class="who">${kind} {{ name }}</span><button class="decide" @click="onDecided({ ok: true })">decide</button><button class="decide-later" @click="later()">later</button><button v-if="onKind" class="is-sheet" @click="onKind('sheet')">is a sheet</button></div>`,
			},
		};
	};
}
vi.mock("./PendingActionDetail.vue", detailStub("held", "held-detail"));
vi.mock("./PendingChatDetail.vue", detailStub("chat", "chat-detail"));
vi.mock("./SheetDetail.vue", detailStub("sheet", "sheet-detail"));
vi.mock("./IntakeReviewDetail.vue", () => ({
	default: {
		props: ["approval", "onDecided"],
		template:
			'<div class="intake-detail"><span class="who">{{ approval.name }}</span><button class="intake-done" @click="onDecided({ ok: true }, approval.name)">done</button></div>',
	},
}));

import { useRoute, useRouter } from "vue-router";
import * as api from "@/api";
import * as approvals from "@/api/approvals";
import ApprovalsBoard from "./ApprovalsBoard.vue";

const route = useRoute();
const router = useRouter();
const HOSTILE = "<script>window.__pwned=1</script>";

const ar = (name, over = {}) => ({
	name,
	title: "Question " + name,
	status: "Pending",
	source: "Chat",
	document_type: "Sales Order",
	creation: "2026-09-01 12:00:00",
	...over,
});
const heldRow = (name, over = {}) => ({
	name,
	kind: "file_box_held",
	status: "Pending",
	summary: "New supplier: Acme",
	document_type: "Supplier",
	waiters_count: 1,
	for_user: "",
	created_at: "2026-09-01 10:00:00",
	...over,
});
const sheetRow = (name, over = {}) => ({
	name,
	kind: "file_box_sheet",
	status: "Pending",
	summary: "Approval sheet: loreal.pdf",
	file_name: "loreal.pdf",
	conversation: "conv-1",
	conversation_title: "",
	document_type: "",
	collecting: 0,
	record_count: 4,
	question_count: 1,
	counts: { Supplier: 1, Item: 3 },
	counts_line: "1 supplier · 3 items · 1 question",
	for_user: "",
	created_at: "2026-09-01 09:30:00",
	...over,
});
const chatRow = (over = {}) => ({
	name: "PA-9",
	kind: "chat",
	status: "Pending",
	summary: "Create a ToDo",
	document_type: "ToDo",
	created_at: "2026-09-01 10:10:00",
	conversation: "conv-1",
	conversation_title: "Quarter close",
	origin_page: "",
	...over,
});
const wikiRow = (over = {}) => ({
	name: "AR-W1",
	title: "Fake Co terms",
	status: "Pending",
	can_approve: 1,
	needs_retry: 0,
	wiki_digest: "d1",
	dropper: "asha@example.com",
	creation: "2026-09-01 10:15:00",
	preview: { slug: "party-fake-co", append_md: "note" },
	...over,
});

let state;
function reset() {
	state = {
		ar: [ar("AR-1"), ar("AR-2")],
		lane: [
			heldRow("PA-1"),
			heldRow("PA-2", {
				status: "Executing",
				summary: HOSTILE,
				waiters_count: 3,
				for_user: "Asha",
				document_type: "",
				created_at: "2026-09-01 10:05:00",
			}),
			chatRow(),
		],
		wiki: [wikiRow()],
		wikiTotal: 1,
		drafts: [],
		reports: [],
	};
}

async function mountBoard(query = {}, params = {}) {
	route.name = params.id ? "ApprovalDetail" : "ApprovalsList";
	route.params = { ...params };
	route.query = { ...query };
	const w = mount(ApprovalsBoard, {
		attachTo: document.body,
		global: { stubs: { "router-link": true } },
	});
	await flushPromises();
	await flushPromises();
	return w;
}

const rail = (w) => w.find('[data-testid="approvals-rail"]');
const group = (w) => w.find('[aria-labelledby="actions-title"]');
const actionRow = (w, text) =>
	group(w)
		.findAll("button")
		.find((b) => b.text().includes(text));
const arRow = (w, name) =>
	rail(w)
		.findAll("button")
		.find((b) => b.text().includes("Question " + name));
const pane = (w) => w.find(".flex-1.overflow-y-auto");
const button = (w, label) => w.findAll("button").find((b) => b.text() === label);

describe("ApprovalsBoard one inbox", () => {
	it("loads the dedicated approval reviewer roster instead of generic sharing users", async () => {
		api.listApprovalReviewers.mockResolvedValueOnce([
			{ name: "reviewer@example.com", full_name: "Eligible Reviewer" },
			{ name: "unnamed@example.com", full_name: null },
		]);
		const w = await board();
		await button(w, "Tag for review").trigger("click");
		await flushPromises();
		expect(api.listApprovalReviewers).toHaveBeenCalledOnce();
		expect(api.listShareableUsers).not.toHaveBeenCalled();
		expect(w.get(".reviewer-options").text()).toContain("Eligible Reviewer");
		expect(w.get(".reviewer-options").text()).toContain("unnamed@example.com");
	});

	let mounted = [];
	beforeEach(() => {
		vi.clearAllMocks();
		reset();
		probe.mounts.length = 0;
		probe.refreshes.length = 0;
		probe.updates = 0;
		probe.docmetaIds.length = 0;
		api.listApprovalsPage.mockImplementation(async () => ({
			rows: state.ar,
			total: state.ar.length,
			has_more: false,
			facets: { document_type: [{ value: "Sales Order", count: state.ar.length }] },
			awaiting_reply: [],
			open_drafts: state.drafts,
			ready_reports: state.reports,
		}));
		approvals.listPendingActionsLane.mockImplementation(async () => ({ rows: state.lane }));
		api.listWikiWriteProposals.mockImplementation(async () => ({
			rows: state.wiki,
			total: state.wikiTotal,
		}));
		approvals.getApproval.mockImplementation(async (name) => ({
			...ar(name),
			question: "Ship it?",
			can_act: 1,
		}));
	});
	afterEach(() => {
		mounted.forEach((w) => w.unmount());
		mounted = [];
	});
	const board = async (...args) => {
		const w = await mountBoard(...args);
		mounted.push(w);
		return w;
	};

	it("stacks no panels: the root is the header, the toolbar and the split view", async () => {
		const w = await board();
		expect(w.element.children).toHaveLength(3);
		expect(w.element.children[2].contains(group(w).element)).toBe(true);
	});

	it("stacks the board and wraps its tag control below lg", async () => {
		const w = await board();
		const split = w.get('[data-testid="approvals-split-view"]');
		expect(split.classes()).toContain("flex-col");
		expect(split.classes()).toContain("lg:flex-row");
		expect(rail(w).classes()).toEqual(
			expect.arrayContaining([
				"w-full",
				"max-h-[30vh]",
				"border-b",
				"lg:w-[var(--approvals-rail-w)]",
				"lg:max-w-[60%]",
				"lg:max-h-none",
				"lg:border-b-0",
				"lg:border-r",
			])
		);
		expect(pane(w).classes()).toEqual(
			expect.arrayContaining(["min-h-0", "min-w-0", "flex-1", "overflow-y-auto"])
		);
		const actions = w.get('[data-testid="approval-decision-actions"]');
		expect(actions.classes()).toContain("flex-wrap");
		expect(button(actions, "Tag for review").exists()).toBe(true);
		expect(w.get('[data-testid="approval-tag-picker"]').classes()).toContain(
			"max-w-[calc(100vw-2rem)]"
		);
	});

	it("opens a Document Intake review in its own form, not the generic decision controls", async () => {
		state.ar = [ar("AR-1", { source: "Intake" }), ar("AR-2")];
		approvals.getApproval.mockImplementation(async (name) => ({
			...ar(name, name === "AR-1" ? { source: "Intake" } : {}),
			question: "Needed",
			can_act: 1,
			intake: { missing: [], read: [], table: null, file: null },
		}));
		const w = await board({}, { id: "AR-1" });
		expect(w.find(".intake-detail .who").text()).toBe("AR-1");
		const decision = pane(w);
		expect(button(decision, "Approve")).toBeUndefined();
		expect(button(decision, "Ignore")).toBeUndefined();
		expect(
			decision.find("textarea, input[placeholder='Add a note - optional']").exists()
		).toBe(false);
		// Settling it drops that row from the Pending rail and refreshes the badge.
		await w.find(".intake-done").trigger("click");
		await flushPromises();
		expect(shell.refresh).toHaveBeenCalled();
		expect(arRow(w, "AR-1")).toBeUndefined();
	});

	it("re-reads both lists when the sidebar badge moves (#616)", async () => {
		const w = await board();
		expect(w.text()).not.toContain("Question AR-3");
		state.ar = [...state.ar, ar("AR-3")];
		state.lane = [...state.lane, heldRow("PA-7", { summary: "New supplier: Late" })];
		const before = [
			api.listApprovalsPage.mock.calls.length,
			approvals.listPendingActionsLane.mock.calls.length,
		];
		shell.store.approvalsCount += 2;
		await flushPromises();
		await flushPromises();
		expect(api.listApprovalsPage.mock.calls.length).toBeGreaterThan(before[0]);
		expect(approvals.listPendingActionsLane.mock.calls.length).toBeGreaterThan(before[1]);
		expect(rail(w).text()).toContain("Question AR-3");
		expect(group(w).text()).toContain("New supplier: Late");
	});

	it("re-reads the questions when the list route is re-entered", async () => {
		const w = await board({}, { id: "AR-1" });
		const calls = api.listApprovalsPage.mock.calls.length;
		route.name = "ApprovalsList";
		route.params = {};
		await flushPromises();
		expect(api.listApprovalsPage.mock.calls.length).toBeGreaterThan(calls);
		expect(w.exists()).toBe(true);
	});

	it("lists every decision above the questions, as text, with kind and type chips", async () => {
		state.wikiTotal = 34;
		const w = await board();
		const g = group(w);
		expect(g.text()).toContain("Needs your decision (4)");
		expect(g.text()).toContain("1 file waiting");
		expect(g.text()).toContain("3 files waiting · dropped by Asha");
		expect(g.text()).toContain("Creating…");
		expect(g.text()).toContain("Quarter close");
		expect(g.text()).toContain("party-fake-co · dropped by asha@example.com");
		for (const chip of ["New record", "Chat action", "Wiki note", "Supplier", "ToDo"])
			expect(g.text()).toContain(chip);
		expect(g.text()).toContain("Unclassified");
		expect(g.text()).toContain("1 of 34 wiki notes");
		expect(g.text()).toContain(HOSTILE);
		expect(w.html()).not.toContain("<script>");
		const text = rail(w).text();
		expect(text.indexOf("Needs your decision")).toBeLessThan(text.indexOf("Questions"));
		expect(text.indexOf("Questions")).toBeLessThan(text.indexOf("Question AR-1"));
		expect(text).toContain("2 of 2 questions");
	});

	it("lists a routine request under Needs your decision with a Routine chip, not under Questions", async () => {
		state.ar = [ar("AR-1"), ar("AR-R", { source: "Routine" })];
		const w = await board();
		const g = group(w);
		expect(g.text()).toContain("Needs your decision (5)");
		const routine = g.findAll("button").find((b) => b.text().includes("Question AR-R"));
		expect(routine.text()).toContain("Routine");
		expect(routine.text()).not.toContain("File Box");
		const text = rail(w).text();
		expect(text.indexOf("Question AR-R")).toBeLessThan(text.indexOf("Questions"));
		expect(text.indexOf("Questions")).toBeLessThan(text.indexOf("Question AR-1"));
		expect(text).toContain("1 of 1 questions");
	});

	// Break: a routine's request opens the generic question pane, so its changes are never seen
	// in full, or the pane jumps to another request after the answer.
	it("a routine request shows its own card, and stays on it after the answer", async () => {
		state.ar = [ar("AR-R", { source: "Routine" }), ar("AR-1")];
		approvals.getApproval.mockImplementation(async (name) => ({
			...ar(name, { source: "Routine" }),
			can_act: 1,
		}));
		approvals.getApprovalCard.mockResolvedValue({
			ok: true,
			data: {
				request: "AR-R",
				title: "Morning bug check",
				agent_name: "Jil Developer",
				started_at: "2026-09-01 06:00:00",
				also_on: ["Telegram"],
				chat: "/jarvis/c/CONV-1",
				open: 1,
			},
		});
		const w = await board({}, { id: "AR-R" });
		const p = w.find('[data-testid="routine-pane"]');
		expect(p.text()).toContain("Morning bug check");
		expect(p.text()).toContain("Jil Developer");
		expect(p.text()).toContain("6:00 AM");
		expect(p.text()).toContain("Telegram");
		expect(p.find(".routine-card .who").text()).toBe("AR-R");
		expect(approvals.getApprovalCard).toHaveBeenCalledWith({ request: "AR-R" });
		await p.find('[data-testid="routine-open-chat"]').trigger("click");
		expect(router.push).toHaveBeenCalledWith("/c/CONV-1");
		api.listApprovalsPage.mockClear();
		shell.refresh.mockClear();
		await p.find(".routine-decide").trigger("click");
		await flushPromises();
		expect(api.listApprovalsPage).toHaveBeenCalled();
		expect(shell.refresh).toHaveBeenCalled();
		expect(w.find('[data-testid="routine-pane"] .who').text()).toBe("AR-R");
	});

	it("a routine request with no card for this person falls back to the generic pane", async () => {
		state.ar = [ar("AR-R", { source: "Routine" })];
		approvals.getApprovalCard.mockResolvedValue({ ok: true, data: null });
		approvals.getApproval.mockImplementation(async (name) => ({
			...ar(name, { source: "Routine" }),
			question: "Ship it?",
			can_act: 1,
		}));
		const w = await board({}, { id: "AR-R" });
		expect(w.find('[data-testid="routine-pane"]').exists()).toBe(false);
		expect(w.text()).toContain("Ship it?");
	});

	it("collapses the group", async () => {
		const w = await board();
		const header = group(w).find("[aria-expanded]");
		await header.trigger("click");
		expect(header.attributes("aria-expanded")).toBe("false");
		expect(group(w).text()).not.toContain("1 file waiting");
	});

	it("opens each kind in its own detail in the right pane, never through get_approval", async () => {
		const w = await board();
		approvals.getApproval.mockClear();
		await actionRow(w, "3 files waiting").trigger("click");
		expect(pane(w).find(".held-detail .who").text()).toBe("held PA-2");
		expect(pane(w).find("h1").text()).toBe(HOSTILE);
		expect(pane(w).text()).toContain("New record");
		expect(pane(w).text()).toContain("Creating…");
		expect(route.name).toBe("ApprovalsList");
		expect(route.query).toEqual({ held: "PA-2" });

		await actionRow(w, "Quarter close").trigger("click");
		expect(pane(w).find(".chat-detail .who").text()).toBe("chat PA-9");
		expect(route.query).toEqual({ held: "PA-9" });

		await actionRow(w, "party-fake-co").trigger("click");
		expect(pane(w).find("h1").text()).toBe("Fake Co terms");
		expect(pane(w).text()).toContain("party-fake-co · dropped by asha@example.com");
		expect(route.query).toEqual({ wiki: "AR-W1" });
		expect(approvals.getApproval).not.toHaveBeenCalled();
		expect(probe.docmetaIds[0].value).toBe("");

		await arRow(w, "AR-2").trigger("click");
		await flushPromises();
		expect(approvals.getApproval).toHaveBeenCalledWith("AR-2");
		expect(route.name).toBe("ApprovalDetail");
		expect(route.params).toEqual({ id: "AR-2" });
		expect(route.query).toEqual({});
		expect(pane(w).text()).not.toContain("dropped by");
		expect(pane(w).text()).toContain("Ship it?");
	});

	it("opens the Jarvis count page only for an eligible approved count plan", async () => {
		state.ar = [ar("AR-COUNT-1", { source: "Agent Review" })];
		approvals.getApproval.mockImplementation(async (name) => ({
			...ar(name, { source: "Agent Review", status: "Approved" }),
			question: "Approve this count plan.",
			can_act: 0,
			count_entry: name === "AR-COUNT-1" ? 1 : 0,
		}));
		const w = await board();
		await flushPromises();

		const record = button(w, "Record physical count");
		expect(record.exists()).toBe(true);
		await record.trigger("click");
		expect(router.push).toHaveBeenLastCalledWith({
			name: "CountPlanDetail",
			params: { request: "AR-COUNT-1" },
		});
	});

	it("a new selection mounts a fresh detail, so the row shown is the row decided", async () => {
		const w = await board();
		await actionRow(w, "1 file waiting").trigger("click");
		await actionRow(w, "3 files waiting").trigger("click");
		expect(probe.mounts).toEqual(["held:PA-1", "held:PA-2"]);
		state.lane = state.lane.filter((r) => r.name !== "PA-2");
		await pane(w).find(".held-detail .decide").trigger("click");
		await flushPromises();
		expect(group(w).text()).not.toContain("3 files waiting");
		expect(group(w).text()).toContain("1 file waiting");
	});

	it("deciding drops the row, refreshes the badge and selects the next row down", async () => {
		const w = await board();
		await actionRow(w, "1 file waiting").trigger("click");
		state.lane = state.lane.filter((r) => r.name !== "PA-1");
		const lanes = approvals.listPendingActionsLane.mock.calls.length;
		await pane(w).find(".held-detail .decide").trigger("click");
		await flushPromises();
		expect(refreshApprovalsCount).toHaveBeenCalled();
		expect(approvals.listPendingActionsLane.mock.calls.length).toBe(lanes + 1);
		expect(group(w).text()).not.toContain("1 file waiting");
		expect(pane(w).find(".held-detail .who").text()).toBe("held PA-2");
		expect(route.query).toEqual({ held: "PA-2" });
	});

	it("deciding a chat card drops it, refreshes the badge and selects the next row", async () => {
		const w = await board();
		await actionRow(w, "Quarter close").trigger("click");
		state.lane = state.lane.filter((r) => r.name !== "PA-9");
		await pane(w).find(".chat-detail .decide").trigger("click");
		await flushPromises();
		expect(refreshApprovalsCount).toHaveBeenCalled();
		expect(group(w).text()).not.toContain("Quarter close");
		expect(pane(w).find("h1").text()).toBe("Fake Co terms");
		expect(route.query).toEqual({ wiki: "AR-W1" });
	});

	it("an answer that lands after a switch settles its own row, not the open one", async () => {
		const w = await board();
		await actionRow(w, "1 file waiting").trigger("click");
		await pane(w).find(".held-detail .decide-later").trigger("click");
		await actionRow(w, "3 files waiting").trigger("click");
		expect(probe.mounts).toEqual(["held:PA-1", "held:PA-2"]);
		state.lane = state.lane.filter((r) => r.name !== "PA-1");
		probe.later({ ok: true });
		await flushPromises();
		expect(refreshApprovalsCount).toHaveBeenCalled();
		expect(group(w).text()).not.toContain("1 file waiting");
		expect(group(w).text()).toContain("3 files waiting");
		expect(pane(w).find(".held-detail .who").text()).toBe("held PA-2");
		expect(route.query).toEqual({ held: "PA-2" });
	});

	it("an answer that lands after the board is gone never navigates back to it", async () => {
		const w = await mountBoard();
		await actionRow(w, "Quarter close").trigger("click");
		await pane(w).find(".chat-detail .decide-later").trigger("click");
		w.unmount();
		router.replace.mockClear();
		router.push.mockClear();
		refreshApprovalsCount.mockClear();
		probe.later({ ok: true });
		await flushPromises();
		expect(router.replace).not.toHaveBeenCalled();
		expect(router.push).not.toHaveBeenCalled();
		expect(refreshApprovalsCount).toHaveBeenCalled();
	});

	it("labels AP review as acknowledgement, never posting approval", async () => {
		state.ar = [ar("AR-1", { source: "Agent Review" })];
		approvals.getApproval.mockImplementation(async (name) => ({
			...ar(name, { source: "Agent Review" }),
			can_act: 1,
			options: [],
			question: "Document review only; no posting is authorised.",
		}));
		api.decideApproval.mockResolvedValue({ resumed: false });
		const wrapper = await board();
		expect(rail(wrapper).text()).toContain("Agent Review");
		expect(button(pane(wrapper), "Approve")).toBeFalsy();
		await button(pane(wrapper), "Acknowledge review").trigger("click");
		await flushPromises();
		expect(api.decideApproval).toHaveBeenCalledWith(
			"AR-1",
			"Review acknowledged: no posting authorised",
			1
		);
	});

	it("labels an Intake review's rail row Intake, not File Box", async () => {
		state.ar = [ar("AR-9", { source: "Intake" })];
		approvals.getApproval.mockImplementation(async (name) => ({
			...ar(name, { source: "Intake" }),
			can_act: 0,
		}));
		const w = await board();
		const badges = w.find('[data-testid="approvals-rail"]').findAll(".badge, [class*=badge]");
		const rail = w.find('[data-testid="approvals-rail"]').text();
		expect(rail).toContain("Intake");
		expect(rail).not.toContain("File Box");
		expect(badges.length).toBeGreaterThan(0);
	});

	it("names the Refresh icon button and keeps the stacked rail within the viewport", async () => {
		const w = await board();
		expect(w.find('button[data-tip="Refresh"]').exists()).toBe(true);
		const rail = w.find('[data-testid="approvals-rail"]');
		// vh, not %: a percentage max-height of an auto-height flex parent is ignored, which let
		// the rail grow over the review form at phone widths.
		expect(rail.classes()).toContain("max-h-[30vh]");
		expect(rail.classes()).toContain("lg:max-h-none");
	});

	// #793: a Chat ask's context_md is agent-derived text. It reaches the pane as
	// literal text, never through the Markdown renderer (which would make a link live).
	describe("context section", () => {
		const LEAD =
			"Send the outstanding email. See [docs](https://example.com) and <b>bold</b>\n```\nfence\n```\n" +
			"x".repeat(200);
		const openWith = async (over) => {
			state.ar = [ar("AR-1", over.row || {})];
			approvals.getApproval.mockImplementation(async (name) => ({
				...ar(name, over.row || {}),
				can_act: 1,
				question: "Which recipients?",
				context_md: over.context_md,
			}));
			const w = await board();
			return pane(w);
		};

		// the DocSection stub exposes its label as data-label
		const labels = (p) =>
			p.findAll("section[data-label]").map((e) => e.attributes("data-label"));

		it("renders a Chat row's context_md as literal text with no anchor or element", async () => {
			const p = await openWith({ context_md: LEAD });
			const block = p.get('[data-testid="approval-context-plain"]');
			expect(block.element.textContent).toBe(LEAD);
			expect(block.find("a").exists()).toBe(false);
			expect(block.find("b").exists()).toBe(false);
			expect(block.classes()).toEqual(
				expect.arrayContaining(["whitespace-pre-wrap", "[overflow-wrap:anywhere]"])
			);
		});

		it("labels a Chat row's lead-in with the assistant name and sets dir=auto", async () => {
			const p = await openWith({ context_md: LEAD });
			expect(labels(p)).toContain("What Jarvis said before asking");
			expect(labels(p)).not.toContain("Context");
			expect(p.get('[data-testid="approval-context-plain"]').attributes("dir")).toBe("auto");
		});

		it("uses the white-label assistant name in the Chat label", async () => {
			const { brand } = await import("@/branding");
			const before = brand.name;
			brand.name = "Acme";
			try {
				const p = await openWith({ context_md: LEAD });
				expect(labels(p)).toContain("What Acme said before asking");
				expect(labels(p)).not.toContain("What Jarvis said before asking");
			} finally {
				brand.name = before;
			}
		});

		it("keeps the Context label on a non-Chat row", async () => {
			const p = await openWith({
				row: { source: "File Box" },
				context_md: "Plain note",
			});
			expect(labels(p)).toContain("Context");
			expect(labels(p)).not.toContain("What Jarvis said before asking");
		});

		it("keeps Markdown for an Agent Review row", async () => {
			const p = await openWith({
				row: { source: "Agent Review" },
				context_md: "See [docs](https://example.com) and **bold**",
			});
			expect(p.find('[data-testid="approval-context-plain"]').exists()).toBe(false);
			expect(p.find(".prose a").attributes("href")).toBe("https://example.com");
			expect(p.find(".prose strong").exists()).toBe(true);
			expect(labels(p)).toContain("Context");
		});

		it("omits the section for a Chat row with an empty context_md", async () => {
			const p = await openWith({ context_md: "" });
			expect(p.find('[data-testid="approval-context-plain"]').exists()).toBe(false);
			expect(labels(p)).not.toContain("Context");
			expect(labels(p)).not.toContain("What Jarvis said before asking");
		});

		it("keeps Markdown rendering for a File Box row", async () => {
			const p = await openWith({
				row: { source: "File Box" },
				context_md: "See [docs](https://example.com) and **bold**",
			});
			expect(p.find('[data-testid="approval-context-plain"]').exists()).toBe(false);
			const a = p.get(".prose a");
			expect(a.attributes("href")).toBe("https://example.com");
			expect(p.find(".prose strong").exists()).toBe(true);
		});
	});

	it("shows source recovery when a saved File Box decision cannot resume", async () => {
		state.ar = [ar("AR-1", { source: "File Box" })];
		approvals.getApproval.mockImplementation(async (name) => ({
			...ar(name, { source: "File Box" }),
			can_act: 1,
			question: "Which supplier?",
		}));
		api.decideApproval.mockResolvedValue({ resumed: false, reason: "source_unavailable" });
		const w = await board();
		await button(pane(w), "Approve").trigger("click");
		await flushPromises();
		expect(toast.warning).toHaveBeenCalledWith(
			"Decision saved. The source file is unavailable. Select a source file, then send a new message to continue."
		);
		expect(toast.success).not.toHaveBeenCalled();
		expect(refreshApprovalsCount).toHaveBeenCalled();
	});

	it("shows source recovery when a saved File Box dismissal cannot resume", async () => {
		state.ar = [ar("AR-1", { source: "File Box" })];
		approvals.getApproval.mockImplementation(async (name) => ({
			...ar(name, { source: "File Box" }),
			can_act: 1,
			question: "Which supplier?",
		}));
		api.dismissApproval.mockResolvedValue({ resumed: false, reason: "source_unavailable" });
		const w = await board();
		await button(pane(w), "Ignore").trigger("click");
		await flushPromises();
		expect(toast.warning).toHaveBeenCalledWith(
			"Decision saved. The source file is unavailable. Select a source file, then send a new message to continue."
		);
		expect(toast.success).not.toHaveBeenCalled();
		expect(refreshApprovalsCount).toHaveBeenCalled();
	});

	it("a question decided after the board is gone never navigates back to it", async () => {
		approvals.getApproval.mockImplementation(async (name) => ({
			...ar(name, { source: "File Box" }),
			can_act: 1,
		}));
		let resolve;
		api.decideApproval.mockReturnValue(new Promise((r) => (resolve = r)));
		const w = await mountBoard();
		await button(pane(w), "Approve").trigger("click");
		w.unmount();
		router.replace.mockClear();
		router.push.mockClear();
		resolve({});
		await flushPromises();
		expect(router.replace).not.toHaveBeenCalled();
		expect(router.push).not.toHaveBeenCalled();
		expect(refreshApprovalsCount).toHaveBeenCalled();
	});

	it("an open detail is not re-rendered by unrelated board updates", async () => {
		const w = await board();
		await actionRow(w, "1 file waiting").trigger("click");
		await flushPromises();
		probe.updates = 0;
		await w.find('input[placeholder="Search approvals"]').setValue("acme");
		await w.find('button[data-tip="Refresh"]').trigger("click");
		await flushPromises();
		expect(probe.updates).toBe(0);
	});

	it("deciding the last decision moves on to the first question", async () => {
		const w = await board();
		await actionRow(w, "party-fake-co").trigger("click");
		state.wiki = [];
		approvals.getApproval.mockClear();
		api.approveWikiWrite.mockResolvedValue({ ok: true, applied: true });
		await button(pane(w), "Approve").trigger("click");
		await flushPromises();
		expect(api.approveWikiWrite).toHaveBeenCalledWith("AR-W1", "d1");
		expect(approvals.getApproval).toHaveBeenCalledWith("AR-1");
		expect(pane(w).text()).not.toContain("dropped by");
		expect(route.params).toEqual({ id: "AR-1" });
		expect(route.query).toEqual({});
	});

	it("a refused wiki approve reloads the list and keeps the note open", async () => {
		const w = await board();
		await actionRow(w, "party-fake-co").trigger("click");
		state.wiki = [wikiRow({ wiki_digest: "d2" })];
		api.approveWikiWrite.mockRejectedValue(
			Object.assign(new Error("This proposal changed since you opened it"), {
				exc_type: "PermissionError",
			})
		);
		const calls = api.listWikiWriteProposals.mock.calls.length;
		await button(pane(w), "Approve").trigger("click");
		await flushPromises();
		expect(api.listWikiWriteProposals.mock.calls.length).toBe(calls + 1);
		expect(pane(w).text()).toContain("This note changed since you opened it");
		expect(route.query).toEqual({ wiki: "AR-W1" });
	});

	it("?held= opens the File Box link's row once the rows load, instead of a question", async () => {
		const w = await board({ held: "PA-2" });
		expect(pane(w).find(".held-detail .who").text()).toBe("held PA-2");
		expect(approvals.getApproval).not.toHaveBeenCalled();
		expect(actionRow(w, "3 files waiting").classes()).toContain("bg-surface-selected");
	});

	it("?held= naming a chat card opens the chat detail", async () => {
		const w = await board({ held: "PA-9" });
		expect(pane(w).find(".chat-detail .who").text()).toBe("chat PA-9");
	});

	it("?wiki= opens the wiki note; with both, held wins", async () => {
		const w = await board({ wiki: "AR-W1" });
		expect(pane(w).text()).toContain("party-fake-co · dropped by asha@example.com");
		const both = await board({ held: "PA-1", wiki: "AR-W1" });
		expect(pane(both).find(".held-detail .who").text()).toBe("held PA-1");
		expect(pane(both).text()).not.toContain("dropped by");
	});

	it("a deep-linked name beyond the loaded rows still opens its detail", async () => {
		const w = await board({ held: "PA-404" });
		expect(pane(w).find(".held-detail .who").text()).toBe("held PA-404");
		// no row to name it: one plain heading, no chip repeating it
		expect(pane(w).find("h1").text()).toBe("New record");
		expect(
			pane(w)
				.findAll(".badge")
				.map((b) => b.text())
		).not.toContain("New record");
	});

	it("?wiki= for a note not in the list says it isn't waiting for this reviewer", async () => {
		const w = await board({ wiki: "AR-404" });
		expect(pane(w).text()).toContain("This wiki note isn't waiting for your review.");
		expect(button(pane(w), "Approve")).toBeFalsy();
	});

	it("a ?held= chat card the rows place late still opens as a chat card", async () => {
		state.lane = [heldRow("PA-1")];
		const w = await board({ held: "PA-9" });
		expect(pane(w).find(".held-detail .who").text()).toBe("held PA-9");
		state.lane = [heldRow("PA-1"), chatRow()];
		await w.find('button[data-tip="Refresh"]').trigger("click");
		await flushPromises();
		expect(pane(w).find(".chat-detail .who").text()).toBe("chat PA-9");
		expect(pane(w).find(".held-detail").exists()).toBe(false);
		expect(route.query).toEqual({ held: "PA-9" });
	});

	it("follows the link as it changes, and ignores a link to what is already open", async () => {
		const w = await board();
		route.query = { held: "PA-9" };
		await flushPromises();
		expect(pane(w).find(".chat-detail .who").text()).toBe("chat PA-9");
		route.query = { held: "PA-9", status: "Pending" };
		await flushPromises();
		expect(probe.mounts).toEqual(["chat:PA-9"]);
	});

	it("waits for the decision rows before saying the board is empty", async () => {
		state.ar = [];
		let resolve;
		approvals.listPendingActionsLane.mockReturnValueOnce(new Promise((r) => (resolve = r)));
		const w = await board();
		expect(rail(w).find(".spinner").exists()).toBe(true);
		expect(rail(w).text()).not.toContain("No pending approvals");
		resolve({ rows: state.lane });
		await flushPromises();
		expect(group(w).text()).toContain("1 file waiting");
		expect(rail(w).text()).not.toContain("No pending approvals");
		expect(rail(w).find(".spinner").exists()).toBe(false);
	});

	it("is empty only when nothing at all waits", async () => {
		state.ar = [];
		state.lane = [];
		state.wiki = [];
		const w = await board();
		expect(group(w).exists()).toBe(false);
		expect(rail(w).text()).toContain("No pending approvals");
	});

	it("search and the type filter apply to the group; the type list has its doctypes", async () => {
		const w = await board();
		const [, type] = w.findAll("select");
		const labels = type.findAll("option").map((o) => o.text());
		expect(labels).toEqual([
			"All types",
			"Sales Order (2)",
			"Supplier (1)",
			"Unclassified (1)",
			"ToDo (1)",
		]);
		await type.setValue("Supplier");
		await flushPromises();
		expect(group(w).text()).toContain("Needs your decision (1)");
		expect(group(w).text()).toContain("1 file waiting");
		expect(group(w).text()).not.toContain("party-fake-co");
		await type.setValue("");
		await flushPromises();
		await w.find('input[placeholder="Search approvals"]').setValue("quarter");
		expect(group(w).text()).toContain("Needs your decision (1)");
		expect(group(w).text()).toContain("Quarter close");
	});

	it("leaving the Pending view hides the group and lets go of its selection", async () => {
		const w = await board();
		await actionRow(w, "1 file waiting").trigger("click");
		const [status] = w.findAll("select");
		await status.setValue("Decided");
		await flushPromises();
		expect(group(w).exists()).toBe(false);
		expect(pane(w).find(".held-detail").exists()).toBe(false);
		expect(route.query).toEqual({ status: "Decided" });
	});

	it("a selected row that leaves the rail keeps its pane and re-reads how it settled", async () => {
		const w = await board();
		await actionRow(w, "1 file waiting").trigger("click");
		state.lane = state.lane.filter((r) => r.name !== "PA-1");
		const lanes = approvals.listPendingActionsLane.mock.calls.length;
		await w.find('button[data-tip="Refresh"]').trigger("click");
		await flushPromises();
		expect(approvals.listPendingActionsLane.mock.calls.length).toBe(lanes + 1);
		expect(group(w).text()).not.toContain("1 file waiting");
		expect(pane(w).find(".held-detail .who").text()).toBe("held PA-1");
		expect(probe.refreshes).toEqual(["held:PA-1"]);
	});

	describe("approval sheets", () => {
		const listing = () =>
			sheetRow("PA-S2", {
				collecting: 1,
				summary: "Approval sheet: kohl.pdf",
				file_name: "kohl.pdf",
				counts: { Item: 1 },
				counts_line: "1 item",
				created_at: "2026-09-01 09:40:00",
			});

		it("a sheet reads as its file and counts, and opens its own detail as ?held=", async () => {
			state.lane.unshift(sheetRow("PA-S1"));
			const w = await board();
			const r = actionRow(w, "1 supplier · 3 items · 1 question");
			expect(r.text()).toContain("loreal.pdf");
			expect(r.findAll(".badge").map((b) => b.text())).toEqual([
				"Approval sheet",
				"Pending",
			]);
			approvals.getApproval.mockClear(); // the first question, auto-selected
			await r.trigger("click");
			expect(pane(w).find(".sheet-detail .who").text()).toBe("sheet PA-S1");
			expect(pane(w).find("h1").text()).toBe("loreal.pdf");
			// named once: the heading has it
			expect(pane(w).find(".sheet-detail").attributes("data-file-name")).toBe("false");
			expect(route.query).toEqual({ held: "PA-S1" });
			expect(approvals.getApproval).not.toHaveBeenCalled();
		});

		it("a sheet still listing shows, but is no button and opens nothing", async () => {
			state.lane.unshift(listing());
			const w = await board();
			// counted like the badge: a sheet still listing waits on no one yet
			expect(group(w).text()).toContain("Needs your decision (4)");
			expect(group(w).text()).toContain("Still listing…");
			expect(group(w).text()).toContain("Opens for review once the run pauses.");
			expect(actionRow(w, "kohl.pdf")).toBeFalsy();
			const row = group(w)
				.findAll("div.text-left")
				.find((d) => d.text().includes("kohl.pdf"));
			expect(row.attributes("tabindex")).toBeUndefined();
			await row.trigger("click");
			expect(route.query).toEqual({});
			expect(pane(w).find(".sheet-detail").exists()).toBe(false);
		});

		it("?held= opens a sheet, listing or not; each selection mounts a fresh detail", async () => {
			state.lane.unshift(sheetRow("PA-S1"), listing());
			const w = await board({ held: "PA-S2" });
			expect(pane(w).find(".sheet-detail .who").text()).toBe("sheet PA-S2");
			await actionRow(w, "loreal.pdf").trigger("click");
			await actionRow(w, "1 file waiting").trigger("click");
			await actionRow(w, "loreal.pdf").trigger("click");
			expect(probe.mounts).toEqual([
				"sheet:PA-S2",
				"sheet:PA-S1",
				"held:PA-1",
				"sheet:PA-S1",
			]);
		});

		it("the type filter matches every doctype a sheet lists", async () => {
			state.lane.unshift(sheetRow("PA-S1"));
			const w = await board();
			const [, type] = w.findAll("select");
			const labels = type.findAll("option").map((o) => o.text());
			expect(labels).toContain("Supplier (2)");
			expect(labels).toContain("Item (1)");
			await type.setValue("Item");
			await flushPromises();
			expect(group(w).text()).toContain("Needs your decision (1)");
			expect(group(w).text()).toContain("loreal.pdf");
		});

		it("search finds a sheet by its file and its counts", async () => {
			state.lane.unshift(sheetRow("PA-S1"));
			const w = await board();
			await w.find('input[placeholder="Search approvals"]').setValue("LOREAL");
			expect(group(w).text()).toContain("Needs your decision (1)");
			await w.find('input[placeholder="Search approvals"]').setValue("3 items");
			expect(group(w).text()).toContain("Needs your decision (1)");
		});

		it("deciding a sheet moves on past a sheet still listing", async () => {
			state.lane.unshift(sheetRow("PA-S1"), listing());
			const w = await board();
			await actionRow(w, "loreal.pdf").trigger("click");
			state.lane = state.lane.filter((r) => r.name !== "PA-S1");
			await pane(w).find(".sheet-detail .decide").trigger("click");
			await flushPromises();
			expect(pane(w).find(".held-detail .who").text()).toBe("held PA-1");
			expect(route.query).toEqual({ held: "PA-1" });
		});

		it("a selected sheet re-reads itself when it seals or starts applying, not otherwise", async () => {
			state.lane.unshift(sheetRow("PA-S1", { collecting: 1 }));
			const w = await board({ held: "PA-S1" });
			await w.find('button[data-tip="Refresh"]').trigger("click");
			await flushPromises();
			expect(probe.refreshes).toEqual([]);
			state.lane[0] = sheetRow("PA-S1");
			await w.find('button[data-tip="Refresh"]').trigger("click");
			await flushPromises();
			expect(probe.refreshes).toEqual(["sheet:PA-S1"]);
			state.lane[0] = sheetRow("PA-S1", { status: "Executing" });
			await w.find('button[data-tip="Refresh"]').trigger("click");
			await flushPromises();
			expect(probe.refreshes).toEqual(["sheet:PA-S1", "sheet:PA-S1"]);
			expect(group(w).text()).toContain("Applying…");
		});

		it("a ?held= name beyond the rows that turns out a sheet reopens as one", async () => {
			const w = await board({ held: "PA-S9" });
			expect(pane(w).find(".held-detail .who").text()).toBe("held PA-S9");
			await pane(w).find(".held-detail .is-sheet").trigger("click");
			expect(pane(w).find(".sheet-detail .who").text()).toBe("sheet PA-S9");
			expect(pane(w).find("h1").text()).toBe("Approval sheet");
			expect(pane(w).find(".sheet-detail").attributes("data-file-name")).toBe("true");
			expect(route.query).toEqual({ held: "PA-S9" });
			expect(probe.mounts).toEqual(["held:PA-S9", "sheet:PA-S9"]);
		});
	});

	it("a failed load says so, with a retry", async () => {
		approvals.listPendingActionsLane.mockRejectedValueOnce(new Error("boom"));
		const w = await board();
		expect(group(w).find('[role="alert"]').text()).toContain("boom");
		await group(w)
			.findAll("button")
			.find((b) => b.text() === "Try again")
			.trigger("click");
		await flushPromises();
		expect(group(w).find('[role="alert"]').exists()).toBe(false);
		expect(group(w).text()).toContain("1 file waiting");
	});

	describe("drafts open in your chats", () => {
		const draft = (over = {}) => ({
			conversation: "conv-d1",
			title: "Quarter close",
			origin_page: "",
			verb: "create",
			doctype: "Sales Order",
			summary: "Sales Order - Fake Co, 2 items",
			last_at: "2026-09-01 11:00:00",
			...over,
		});
		const drafts = (w) => w.find('[aria-labelledby="drafts-title"]');

		it("lists each open draft read-only and opens its chat", async () => {
			state.drafts = [
				draft(),
				draft({
					conversation: "conv-d2",
					title: "",
					origin_page: "dashboards",
					verb: "update",
					doctype: "Customer",
					summary: "",
				}),
			];
			const w = await board();
			expect(drafts(w).find("#drafts-title").text()).toBe("Drafts open in your chats");
			const rows = drafts(w).findAll("button");
			const lines = (r) =>
				[...r.findAll(".truncate"), r.find(".badge")].map((e) => e.text());
			expect(rows.map(lines)).toEqual([
				["Sales Order - Fake Co, 2 items", "Quarter close", "Create Sales Order"],
				["Update Customer", "Untitled chat", "Update Customer"],
			]);
			await rows[0].trigger("click");
			expect(router.push).toHaveBeenLastCalledWith("/c/conv-d1");
			await rows[1].trigger("click");
			expect(router.push).toHaveBeenLastCalledWith({
				name: "DashboardsPage",
				query: { conversation: "conv-d2" },
			});
			// nothing to decide here: the count is the 3 lane rows + 1 wiki note only
			expect(group(w).text()).toContain("Needs your decision (4)");
		});

		it("shows a card's text as text", async () => {
			state.drafts = [draft({ summary: HOSTILE })];
			const w = await board();
			expect(drafts(w).text()).toContain(HOSTILE);
			expect(window.__pwned).toBeUndefined();
		});

		it("with nothing else waiting, the empty state sits below the strip", async () => {
			state.ar = [];
			state.lane = [];
			state.wiki = [];
			state.wikiTotal = 0;
			state.drafts = [draft()];
			const w = await board();
			expect(drafts(w).exists()).toBe(true);
			const empty = rail(w).find(".text-center");
			expect(empty.classes()).toContain("py-16");
			expect(empty.classes()).not.toContain("h-full");
		});

		it("is hidden when there are none, and outside the Pending view", async () => {
			let w = await board();
			expect(drafts(w).exists()).toBe(false);
			state.drafts = [draft()];
			w = await board({ status: "Decided" });
			expect(drafts(w).exists()).toBe(false);
		});
	});
	describe("reports ready in your chats", () => {
		const report = (over = {}) => ({
			conversation: "conv-r1",
			title: "Stock check",
			origin_page: "",
			run: "PR-1",
			report_name: "Stock Balance",
			filters: "Fake Co · 01-09-2026",
			status: "ready",
			ready_at: "2026-10-07 14:03:00",
			...over,
		});
		const reports = (w) => w.find('[aria-labelledby="reports-title"]');

		it("lists each ready report and opens its chat", async () => {
			state.reports = [
				report(),
				report({
					conversation: "conv-r2",
					run: "PR-2",
					title: "",
					origin_page: "dashboards",
				}),
			];
			const w = await board();
			expect(reports(w).find("#reports-title").text()).toBe("Reports ready in your chats");
			const rows = reports(w).findAll("button");
			expect(rows[0].findAll(".truncate").map((e) => e.text())).toEqual([
				"Stock Balance",
				"Fake Co · 01-09-2026 · Stock check",
			]);
			expect(rows[0].text()).toContain("Ready 5 minutes ago");
			await rows[0].trigger("click");
			expect(router.push).toHaveBeenLastCalledWith("/c/conv-r1");
			await rows[1].trigger("click");
			expect(router.push).toHaveBeenLastCalledWith({
				name: "DashboardsPage",
				query: { conversation: "conv-r2" },
			});
		});

		it("shows a report's text as text", async () => {
			state.reports = [report({ report_name: HOSTILE })];
			const w = await board();
			expect(reports(w).text()).toContain(HOSTILE);
			expect(window.__pwned).toBeUndefined();
		});

		it("with nothing else waiting, the empty state sits below the list", async () => {
			state.ar = [];
			state.lane = [];
			state.wiki = [];
			state.wikiTotal = 0;
			state.reports = [report()];
			const w = await board();
			const empty = rail(w).find(".text-center");
			expect(empty.classes()).toContain("py-16");
			expect(empty.classes()).not.toContain("h-full");
		});

		it("is hidden when there are none, and outside the Pending view", async () => {
			let w = await board();
			expect(reports(w).exists()).toBe(false);
			state.reports = [report()];
			w = await board({ status: "Decided" });
			expect(reports(w).exists()).toBe(false);
		});
	});

	describe("resizable rail", () => {
		const KEY = "jarvis-approvals-rail-width:me@example.com";
		const sep = (w) => w.get('[data-testid="approvals-rail-resizer"]');
		const railW = (w) => rail(w).element.style.getPropertyValue("--approvals-rail-w");
		const valueNow = (w) => Number(sep(w).attributes("aria-valuenow"));
		const press = (w, key) => sep(w).trigger("keydown", { key });
		let matches;
		beforeEach(() => {
			localStorage.clear();
			matches = true;
			// jsdom has no layout: a 1200px board, so the max is min(640, 720) = 640
			vi.spyOn(HTMLElement.prototype, "clientWidth", "get").mockReturnValue(1200);
			window.matchMedia = vi.fn(() => ({
				matches,
				addEventListener() {},
				removeEventListener() {},
			}));
		});
		afterEach(() => {
			vi.restoreAllMocks();
			delete window.matchMedia;
			localStorage.clear();
		});

		it("renders an accessible vertical separator that is hidden below lg", async () => {
			const w = await board();
			const s = sep(w);
			expect(s.attributes()).toMatchObject({
				role: "separator",
				"aria-orientation": "vertical",
				"aria-label": "Resize list",
				tabindex: "0",
				"aria-valuemin": "260",
				"aria-valuemax": "640",
				"aria-valuenow": "360",
			});
			expect(s.classes()).toEqual(expect.arrayContaining(["hidden", "lg:block"]));
			expect(railW(w)).toBe("360px");
			// DOM order: rail, separator, detail pane
			const split = w.get('[data-testid="approvals-split-view"]').element;
			expect([...split.children].indexOf(s.element)).toBe(1);
		});

		it("arrow keys step by 16px and Home/End jump to the clamps", async () => {
			const w = await board();
			await press(w, "ArrowRight");
			expect(valueNow(w)).toBe(376);
			expect(railW(w)).toBe("376px");
			await press(w, "ArrowLeft");
			await press(w, "ArrowLeft");
			expect(valueNow(w)).toBe(344);
			await press(w, "Home");
			expect(valueNow(w)).toBe(260);
			await press(w, "ArrowLeft");
			expect(valueNow(w)).toBe(260);
			await press(w, "End");
			expect(valueNow(w)).toBe(640);
			await press(w, "ArrowRight");
			expect(valueNow(w)).toBe(640);
			await press(w, "a");
			expect(valueNow(w)).toBe(640);
		});

		it("caps the max at 60% of a narrower board", async () => {
			vi.spyOn(HTMLElement.prototype, "clientWidth", "get").mockReturnValue(800);
			const w = await board();
			await press(w, "End");
			expect(valueNow(w)).toBe(480);
			expect(sep(w).attributes("aria-valuemax")).toBe("480");
		});

		it("drags with pointer events and capture, clamped, persisting on release", async () => {
			const w = await board();
			const s = sep(w);
			const capture = vi.fn();
			const release = vi.fn();
			s.element.setPointerCapture = capture;
			s.element.releasePointerCapture = release;
			await s.trigger("pointerdown", { clientX: 360, pointerId: 7, button: 0 });
			expect(capture).toHaveBeenCalledWith(7);
			await s.trigger("pointermove", { clientX: 460 });
			expect(valueNow(w)).toBe(460);
			await s.trigger("pointermove", { clientX: 5000 });
			expect(valueNow(w)).toBe(640);
			await s.trigger("pointermove", { clientX: -5000 });
			expect(valueNow(w)).toBe(260);
			await s.trigger("pointermove", { clientX: 420 });
			expect(localStorage.getItem(KEY)).toBeNull(); // not until release
			await s.trigger("pointerup", { pointerId: 7 });
			expect(release).toHaveBeenCalledWith(7);
			expect(localStorage.getItem(KEY)).toBe("420");
			// moves after release do nothing
			await s.trigger("pointermove", { clientX: 600 });
			expect(valueNow(w)).toBe(420);
		});

		it("persists keyboard changes per user and restores them on the next mount", async () => {
			let w = await board();
			await press(w, "ArrowRight");
			expect(localStorage.getItem(KEY)).toBe("376");
			w.unmount();
			mounted = [];
			w = await board();
			expect(valueNow(w)).toBe(376);
			expect(railW(w)).toBe("376px");
		});

		it("falls back to the default on a corrupt stored value", async () => {
			for (const bad of ["abc", "", "-40", "0", "Infinity", "NaN"]) {
				localStorage.setItem(KEY, bad);
				const w = await board();
				expect(valueNow(w)).toBe(360);
				w.unmount();
				mounted = [];
			}
		});

		it("clamps an out-of-range stored width", async () => {
			localStorage.setItem(KEY, "9000");
			let w = await board();
			expect(valueNow(w)).toBe(640);
			w.unmount();
			mounted = [];
			localStorage.setItem(KEY, "40");
			w = await board();
			expect(valueNow(w)).toBe(260);
		});

		it("keeps working when localStorage throws", async () => {
			vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => {
				throw new Error("blocked");
			});
			vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
				throw new Error("blocked");
			});
			const w = await board();
			expect(valueNow(w)).toBe(360);
			await press(w, "ArrowRight");
			expect(valueNow(w)).toBe(376);
		});

		it("double-click resets to the default and forgets the stored width", async () => {
			const w = await board();
			await press(w, "End");
			expect(localStorage.getItem(KEY)).toBe("640");
			await sep(w).trigger("dblclick");
			expect(valueNow(w)).toBe(360);
			expect(railW(w)).toBe("360px");
			expect(localStorage.getItem(KEY)).toBeNull();
		});

		const bodyDragging = () =>
			document.body.classList.contains("select-none") &&
			document.body.classList.contains("cursor-col-resize");
		const bodyClean = () =>
			!document.body.classList.contains("select-none") &&
			!document.body.classList.contains("cursor-col-resize");
		const startDrag = (w) =>
			sep(w).trigger("pointerdown", { clientX: 360, pointerId: 3, button: 0 });
		const setHost = (px) =>
			vi.spyOn(HTMLElement.prototype, "clientWidth", "get").mockReturnValue(px);

		it("adds the body classes on drag start and removes them on pointerup", async () => {
			const w = await board();
			expect(bodyClean()).toBe(true);
			await startDrag(w);
			expect(bodyDragging()).toBe(true);
			await sep(w).trigger("pointerup", { pointerId: 3 });
			expect(bodyClean()).toBe(true);
		});

		it.each(["pointercancel", "lostpointercapture"])(
			"%s ends the drag: body classes cleared, later moves ignored, width persisted",
			async (type) => {
				const w = await board();
				await startDrag(w);
				await sep(w).trigger("pointermove", { clientX: 440 });
				expect(valueNow(w)).toBe(440);
				await sep(w).trigger(type, { pointerId: 3 });
				expect(bodyClean()).toBe(true);
				expect(localStorage.getItem(KEY)).toBe("440");
				await sep(w).trigger("pointermove", { clientX: 600 });
				expect(valueNow(w)).toBe(440);
			}
		);

		it("a throwing setPointerCapture never leaves the drag stuck", async () => {
			const w = await board();
			sep(w).element.setPointerCapture = () => {
				throw new DOMException("stale pointer", "NotFoundError");
			};
			await startDrag(w);
			// the drag still runs, and ends cleanly
			await sep(w).trigger("pointermove", { clientX: 420 });
			expect(valueNow(w)).toBe(420);
			await sep(w).trigger("pointerup", { pointerId: 3 });
			expect(bodyClean()).toBe(true);
			await sep(w).trigger("pointermove", { clientX: 500 });
			expect(valueNow(w)).toBe(420);
		});

		it("exposes aria-valuetext in pixels", async () => {
			const w = await board();
			expect(sep(w).attributes("aria-valuetext")).toBe("360 pixels");
			await press(w, "ArrowRight");
			expect(sep(w).attributes("aria-valuetext")).toBe("376 pixels");
		});

		it("without ResizeObserver, a window resize re-measures and re-clamps", async () => {
			const w = await board();
			await press(w, "End");
			expect(valueNow(w)).toBe(640);
			setHost(800);
			window.dispatchEvent(new Event("resize"));
			await flushPromises();
			expect(sep(w).attributes("aria-valuemax")).toBe("480");
			expect(valueNow(w)).toBe(480);
			expect(railW(w)).toBe("480px");
			// the preference survives: the board growing back restores it
			setHost(1200);
			window.dispatchEvent(new Event("resize"));
			await flushPromises();
			expect(valueNow(w)).toBe(640);
		});

		it("without ResizeObserver, unmounting removes the window listener", async () => {
			const add = vi.spyOn(window, "addEventListener");
			const remove = vi.spyOn(window, "removeEventListener");
			const w = await board();
			expect(add.mock.calls.filter(([t]) => t === "resize")).toHaveLength(1);
			w.unmount();
			mounted = [];
			expect(remove.mock.calls.filter(([t]) => t === "resize")).toHaveLength(1);
		});

		describe("with ResizeObserver", () => {
			let observers;
			beforeEach(() => {
				observers = [];
				globalThis.ResizeObserver = class {
					constructor(cb) {
						this.cb = cb;
						this.observe = vi.fn();
						this.disconnect = vi.fn();
						observers.push(this);
					}
				};
			});
			afterEach(() => delete globalThis.ResizeObserver);

			it("observes the board, re-clamps when it shrinks, and disconnects on unmount", async () => {
				const add = vi.spyOn(window, "addEventListener");
				const w = await board();
				expect(observers).toHaveLength(1);
				const split = w.get('[data-testid="approvals-split-view"]').element;
				expect(observers[0].observe).toHaveBeenCalledWith(split);
				// the observer replaces the window listener
				expect(add.mock.calls.filter(([t]) => t === "resize")).toHaveLength(0);
				await press(w, "End");
				expect(valueNow(w)).toBe(640);
				// the sidebar expands: the board narrows without any window resize
				setHost(700);
				observers[0].cb();
				await flushPromises();
				expect(sep(w).attributes("aria-valuemax")).toBe("420");
				expect(valueNow(w)).toBe(420);
				expect(sep(w).attributes("aria-valuetext")).toBe("420 pixels");
				w.unmount();
				mounted = [];
				expect(observers[0].disconnect).toHaveBeenCalledOnce();
			});
		});

		it("ends an active drag when the layout flips to stacked", async () => {
			const w = await board();
			await startDrag(w);
			expect(bodyDragging()).toBe(true);
			matches = false;
			window.dispatchEvent(new Event("resize"));
			await flushPromises();
			expect(bodyClean()).toBe(true);
			await sep(w).trigger("pointermove", { clientX: 500 });
			expect(valueNow(w)).toBe(360);
		});

		it("is inert below lg: keys, drag and double-click change nothing", async () => {
			matches = false;
			const w = await board();
			await press(w, "ArrowRight");
			await press(w, "End");
			expect(valueNow(w)).toBe(360);
			await sep(w).trigger("pointerdown", { clientX: 360, pointerId: 1, button: 0 });
			await sep(w).trigger("pointermove", { clientX: 500 });
			expect(valueNow(w)).toBe(360);
			expect(document.body.classList.contains("select-none")).toBe(false);
			expect(localStorage.getItem(KEY)).toBeNull();
		});
	});
});
