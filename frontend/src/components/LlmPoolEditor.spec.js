import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";

/**
 * LlmPoolEditor: the three behaviours that decide whether "Connect means
 * connected" is actually true.
 *
 *   1. Disconnecting an account PERSISTS. It used to only filter the local array,
 *      so the chip vanished and the account stayed live on the agent until the
 *      next load() put it back on screen.
 *   2. An apply started from one row must not touch the row the customer is
 *      half-way through adding: not save it unfinished, and not let the reseed
 *      that follows delete it.
 *   3. Observation of a slow apply continues after the 90s blocking wait gives
 *      up, so "it will finish on its own" comes true on the screen the customer
 *      is looking at.
 *
 * The fake server below is deliberately real about the round trip: saveLlmPool
 * stores what it was sent and getLlmConfig hands it back, because every one of
 * these defects only shows itself in what load() reseeds afterwards.
 */

const api = vi.hoisted(() => ({
	getLlmConfig: vi.fn(),
	getLlmSyncStatus: vi.fn(),
	getPresetCatalog: vi.fn(),
	getModelCatalogUi: vi.fn(),
	saveLlmPool: vi.fn(),
	disconnectLlm: vi.fn(),
	testLlmApiKey: vi.fn(),
	disconnectSubscription: vi.fn(),
	getDirectSubscriptionStatus: vi.fn(),
	beginPoolAccountSignin: vi.fn(),
	completePoolAccountSignin: vi.fn(),
	beginClaudeCliLogin: vi.fn(),
	completeClaudeCliLogin: vi.fn(),
	cancelClaudeCliLogin: vi.fn(),
}));
vi.mock("@/api", () => api);

// frappe-ui is only reachable through @/utils/datetime here (DirectSubscriptionCard),
// and its ESM entry does not resolve under vitest.
vi.mock("frappe-ui", () => ({
	call: vi.fn(),
	dayjs: () => ({ format: () => "", fromNow: () => "", isValid: () => false }),
	dayjsLocal: () => ({ format: () => "", fromNow: () => "", isValid: () => false }),
	getConfig: () => null,
	toast: { error: vi.fn(), success: vi.fn() },
	FeatherIcon: { name: "FeatherIcon", props: ["name"], template: "<span/>" },
	Badge: {
		name: "Badge",
		props: ["label", "theme", "variant"],
		template: `<span class="stub-badge" :data-label="label">{{ label }}</span>`,
	},
}));

const answer = vi.hoisted(() => ({ confirm: true }));
vi.mock("@/composables/useConfirm", () => ({
	useConfirm: () => ({ confirm: async () => answer.confirm }),
	confirm: async () => answer.confirm,
	confirmState: { value: null },
	settleConfirm: () => {},
}));

import LlmPoolEditor from "./LlmPoolEditor.vue";
import { MODEL_CATALOG_UI } from "@/lib/__fixtures__/modelCatalogUi.fixtures.js";

const clone = (v) => JSON.parse(JSON.stringify(v));

// The pool the fake server currently holds. saveLlmPool overwrites it, exactly as
// save_llm_pool does, so the load() inside runApply reseeds from what was really sent.
let serverPool;
let syncStatus;

function account(ref, email) {
	return { upstream: "openai", account_ref: ref, label: email, account_email: email };
}
function subModel(model, order, accounts) {
	return { model, order, subscription: { rotation: "sticky", accounts } };
}
function keyModel(provider, model, order) {
	return { provider, model, order, has_key: true };
}

function setPool(models) {
	serverPool = {
		models: clone(models),
		preset: "",
		routing_mode: "failover",
		proxy_active: true,
	};
}

beforeEach(() => {
	vi.clearAllMocks();
	answer.confirm = true;
	setPool([]);
	syncStatus = {
		last_sync_status: "ok (restart via admin)",
		pending: false,
		subscription_status: "",
		warnings: [],
		model_statuses: [],
	};
	api.getLlmConfig.mockImplementation(async () => clone(serverPool));
	api.getLlmSyncStatus.mockImplementation(async () => clone(syncStatus));
	api.getPresetCatalog.mockImplementation(async () => []);
	api.getModelCatalogUi.mockImplementation(async () => clone(MODEL_CATALOG_UI));
	api.saveLlmPool.mockImplementation(async (models, preset) => {
		serverPool.models = clone(models);
		serverPool.preset = preset || "";
		return {};
	});
	// disconnect_llm empties the pool server-side; the reseed that follows has to
	// see that, or the editor would keep showing the models it just deleted.
	api.disconnectLlm.mockImplementation(async () => {
		serverPool.models = [];
		serverPool.preset = "";
		serverPool.proxy_active = false;
		syncStatus = { ...syncStatus, last_sync_status: "disconnected", pending: false };
		return { disconnected: true };
	});
});

afterEach(() => {
	vi.useRealTimers();
});

// Let the component's own setTimeout(0) poll tick and every awaited promise land.
async function idle() {
	for (let i = 0; i < 6; i++) {
		await flushPromises();
		await new Promise((r) => setTimeout(r, 1));
	}
	await flushPromises();
}

// A promise the test settles by hand, to hold one fetch open.
function deferred() {
	let resolve, reject;
	const promise = new Promise((res, rej) => {
		resolve = res;
		reject = rej;
	});
	return { promise, resolve, reject };
}

async function mountEditor(props = {}) {
	const w = mount(LlmPoolEditor, { props });
	await idle();
	return w;
}

const savedModels = () => api.saveLlmPool.mock.calls[api.saveLlmPool.mock.calls.length - 1][0];

describe("disconnecting an account persists (defect 1)", () => {
	it("writes the pool without the disconnected account", async () => {
		setPool([
			subModel("gpt-5", 0, [account("SUB_a", "a@x.com"), account("SUB_b", "b@x.com")]),
			keyModel("openai", "gpt-4o", 1),
		]);
		const w = await mountEditor();
		expect(w.vm.rows[0].accounts).toHaveLength(2);

		await w.vm.removeAccount(w.vm.rows[0], 1);
		await idle();

		expect(api.saveLlmPool).toHaveBeenCalledTimes(1);
		const sub = savedModels().find((m) => m.subscription);
		expect(sub.subscription.accounts).toHaveLength(1);
		expect(sub.subscription.accounts[0].account_ref).toBe("SUB_a");
		// And the reseed from the server agrees, which is the half that used to lie.
		expect(w.vm.rows[0].accounts).toHaveLength(1);
	});

	it("puts the chip back when nothing could be written", async () => {
		setPool([
			subModel("gpt-5", 0, [account("SUB_a", "a@x.com"), account("SUB_b", "b@x.com")]),
			keyModel("openai", "gpt-4o", 1),
		]);
		api.saveLlmPool.mockRejectedValue(new Error("fleet unreachable"));
		const w = await mountEditor();

		await w.vm.removeAccount(w.vm.rows[0], 1);
		await idle();

		expect(w.vm.rows[0].accounts).toHaveLength(2);
		expect(w.vm.applyResult.kind).toBe("failed");
	});

	it("does nothing without a confirmation", async () => {
		setPool([
			subModel("gpt-5", 0, [account("SUB_a", "a@x.com"), account("SUB_b", "b@x.com")]),
			keyModel("openai", "gpt-4o", 1),
		]);
		answer.confirm = false;
		const w = await mountEditor();

		await w.vm.removeAccount(w.vm.rows[0], 1);
		await idle();

		expect(api.saveLlmPool).not.toHaveBeenCalled();
		expect(w.vm.rows[0].accounts).toHaveLength(2);
	});

	it("removes the model too when its last account goes, and says so first", async () => {
		setPool([
			subModel("gpt-5", 0, [account("SUB_a", "a@x.com")]),
			keyModel("openai", "gpt-4o", 1),
		]);
		const w = await mountEditor();

		await w.vm.removeAccount(w.vm.rows[0], 0);
		await idle();

		// An accountless subscription row cannot answer a turn, so it leaves the pool
		// with its last account rather than being written back unusable.
		expect(savedModels()).toHaveLength(1);
		expect(savedModels()[0].subscription).toBeUndefined();
		expect(w.vm.rows).toHaveLength(1);
	});

	it("refuses to disconnect the only account of the only model", async () => {
		setPool([subModel("gpt-5", 0, [account("SUB_a", "a@x.com")])]);
		const w = await mountEditor();

		await w.vm.removeAccount(w.vm.rows[0], 0);
		await idle();

		expect(api.saveLlmPool).not.toHaveBeenCalled();
		expect(w.vm.rows[0].accounts).toHaveLength(1);
		expect(w.vm.applyResult.kind).toBe("failed");
		expect(w.vm.applyResult.text).toMatch(/only model/i);
	});

	it("stays local in onboarding, where the wizard footer owns the save", async () => {
		setPool([subModel("gpt-5", 0, [account("SUB_a", "a@x.com")])]);
		const w = await mountEditor({ modes: ["quick"], footerless: true });

		await w.vm.removeAccount(w.vm.rows[0], 0);
		await idle();

		expect(api.saveLlmPool).not.toHaveBeenCalled();
		expect(w.vm.rows[0].accounts).toHaveLength(0);
	});
});

describe("an in-progress add survives an unrelated apply (defect 2)", () => {
	it("keeps a fresh, unconnected subscription row and its open panel", async () => {
		setPool([keyModel("openai", "gpt-4o", 0), keyModel("anthropic", "claude-sonnet-4", 1)]);
		const w = await mountEditor();

		w.vm.openAdd();
		const addUid = w.vm.panel.uid;
		expect(w.vm.rows).toHaveLength(3);

		await w.vm.remove(0);
		await idle();

		// The unrelated Remove saved ONLY the real models...
		expect(savedModels()).toHaveLength(1);
		expect(savedModels()[0].model).toBe("claude-sonnet-4");
		// ...and the half-started row (plus the panel sitting on it) is still there.
		expect(w.vm.rows.some((r) => r._uid === addUid)).toBe(true);
		expect(w.vm.panel.open).toBe(true);
		expect(w.vm.panel.uid).toBe(addUid);
	});

	it("keeps a half-typed API-key row without saving it unfinished", async () => {
		setPool([keyModel("openai", "gpt-4o", 0), keyModel("anthropic", "claude-sonnet-4", 1)]);
		const w = await mountEditor();

		w.vm.openAdd();
		w.vm.setPanelSource("api_key");
		const addUid = w.vm.panel.uid;
		const draft = w.vm.rows.find((r) => r._uid === addUid);
		draft.provider = "OpenAI";
		draft.model = "gpt-4o-mini";
		draft.apiKey = "sk-still-being-typed";

		await w.vm.remove(0);
		await idle();

		// A row nobody pressed Connect on is not a model, so it is not in the payload
		// (it is also not empty, so pruning alone would have saved it).
		expect(savedModels().map((m) => m.model)).toEqual(["claude-sonnet-4"]);
		const kept = w.vm.rows.find((r) => r._uid === addUid);
		expect(kept).toBeTruthy();
		expect(kept.apiKey).toBe("sk-still-being-typed");
		expect(w.vm.panel.open).toBe(true);
	});

	it("does not let a half-typed row count as the spare model", async () => {
		setPool([keyModel("openai", "gpt-4o", 0)]);
		const w = await mountEditor();

		w.vm.openAdd();
		w.vm.setPanelSource("api_key");
		const draft = w.vm.rows.find((r) => r._uid === w.vm.panel.uid);
		draft.provider = "OpenAI";
		draft.model = "gpt-4o-mini";
		draft.apiKey = "sk-still-being-typed";

		await w.vm.remove(0);
		await idle();

		// Still the LAST model, so this is a disconnect - a half-typed row nobody
		// pressed Connect on is not the spare that would have made it a plain Remove.
		expect(api.saveLlmPool).not.toHaveBeenCalled();
		expect(api.disconnectLlm).toHaveBeenCalledTimes(1);
	});

	it("still sends a row whose write already landed", async () => {
		// A Connect that persisted and then failed to APPLY leaves the add panel open on
		// a row the server already holds. That row must not be held back afterwards, or
		// the next unrelated apply would silently delete a model the customer connected.
		setPool([keyModel("openai", "gpt-4o", 0), keyModel("anthropic", "claude-sonnet-4", 1)]);
		syncStatus = { ...syncStatus, last_sync_status: "failed: fleet returned 502" };
		// Connect probes the key live before it writes anything; the provider accepts.
		api.testLlmApiKey.mockResolvedValue({ ok: true, checks: [{ detail: "accepted" }] });
		const w = await mountEditor();

		w.vm.openAdd();
		w.vm.setPanelSource("api_key");
		const addUid = w.vm.panel.uid;
		const draft = w.vm.rows.find((r) => r._uid === addUid);
		draft.provider = "OpenAI";
		draft.model = "gpt-4o-mini";
		draft.apiKey = "sk-live";
		draft.hasKey = false;
		// Let the panel's field watcher settle before Connect: it invalidates any Test
		// verdict in flight, and would discard this one as stale mid-probe.
		await flushPromises();

		// Connect from the row itself: the write lands, the apply then fails.
		await w.vm.connectApiKeyRow(draft);
		await idle();
		expect(w.vm.applyResult.kind).toBe("failed");
		expect(savedModels().map((m) => m.model)).toContain("gpt-4o-mini");

		syncStatus = { ...syncStatus, last_sync_status: "ok (restart via admin)" };
		api.saveLlmPool.mockClear();
		await w.vm.remove(0);
		await idle();

		expect(savedModels().map((m) => m.model)).toContain("gpt-4o-mini");
	});
});

describe("removing the last model disconnects the workspace", () => {
	it("calls disconnect instead of saving a pool the server would refuse", async () => {
		setPool([keyModel("openai", "gpt-4o", 0)]);
		const w = await mountEditor();

		await w.vm.remove(0);
		await idle();

		expect(api.disconnectLlm).toHaveBeenCalledTimes(1);
		// save_llm_pool rejects an empty list, so reaching it at all would be the bug.
		expect(api.saveLlmPool).not.toHaveBeenCalled();
		expect(w.vm.applyResult.kind).toBe("ok");
		expect(w.vm.applyResult.text).toMatch(/^Disconnected/);
	});

	it("clears the list instead of leaving the deleted model on screen", async () => {
		setPool([keyModel("openai", "gpt-4o", 0)]);
		const w = await mountEditor();

		await w.vm.remove(0);
		await idle();

		// The whole point of Disconnect: the model is gone, so the list is empty and
		// the template's "No models yet. Add one below." empty state takes over. A
		// blank placeholder row here would render as a row numbered "1" carrying no
		// provider and no model, which reads as though something were still connected.
		expect(w.vm.rows).toHaveLength(0);
		// An empty pool is the SAVED state, not unsaved work. While it read as dirty,
		// accountHealth flipped every pill to "Pending re-check" on an empty pool.
		expect(w.vm.dirty).toBe(false);
	});

	it("still clears the list when the reload after the disconnect fails", async () => {
		setPool([keyModel("openai", "gpt-4o", 0)]);
		const w = await mountEditor();
		// The disconnect itself succeeds; only the refetch that follows it falls over.
		// This is the exact shape of the original defect: load() aborts inside its
		// catch before reassigning rows, so the just-deleted model survived on screen
		// underneath the "Disconnected" banner, pill reading "Pending re-check".
		api.getLlmConfig.mockRejectedValueOnce(new Error("network"));

		await w.vm.remove(0);
		await idle();

		expect(api.disconnectLlm).toHaveBeenCalledTimes(1);
		expect(w.vm.rows).toHaveLength(0);
	});

	it("keeps Remove as an ordinary edit while another model is left", async () => {
		setPool([keyModel("openai", "gpt-4o", 0), keyModel("anthropic", "claude-sonnet-4", 1)]);
		const w = await mountEditor();

		await w.vm.remove(0);
		await idle();

		expect(api.disconnectLlm).not.toHaveBeenCalled();
		expect(savedModels().map((m) => m.model)).toEqual(["claude-sonnet-4"]);
	});

	it("labels the action for what it will do before it is pressed", async () => {
		setPool([keyModel("openai", "gpt-4o", 0), keyModel("anthropic", "claude-sonnet-4", 1)]);
		const w = await mountEditor();
		expect(w.vm.isLastConnectedRow(w.vm.rows[0])).toBe(false);

		setPool([keyModel("openai", "gpt-4o", 0)]);
		const only = await mountEditor();
		expect(only.vm.isLastConnectedRow(only.vm.rows[0])).toBe(true);
	});

	it("does nothing without a confirmation", async () => {
		setPool([keyModel("openai", "gpt-4o", 0)]);
		answer.confirm = false;
		const w = await mountEditor();

		await w.vm.remove(0);
		await idle();

		expect(api.disconnectLlm).not.toHaveBeenCalled();
		expect(w.vm.rows).toHaveLength(1);
	});

	it("reports a failed disconnect instead of claiming the keys are gone", async () => {
		setPool([keyModel("openai", "gpt-4o", 0)]);
		api.disconnectLlm.mockRejectedValue(new Error("admin unreachable"));
		const w = await mountEditor();

		await w.vm.remove(0);
		await idle();

		expect(w.vm.applyResult.kind).toBe("failed");
		expect(w.vm.busy.active).toBe(false);
		// The pool is untouched on screen because it is untouched on the server.
		expect(w.vm.rows[0].model).toBe("gpt-4o");
	});

	it("is never offered in onboarding, which has nothing to disconnect from", async () => {
		setPool([keyModel("openai", "gpt-4o", 0)]);
		const w = await mountEditor({ modes: ["quick"], footerless: true });
		expect(w.vm.isLastConnectedRow(w.vm.rows[0])).toBe(false);

		await w.vm.remove(0);
		await idle();

		expect(api.disconnectLlm).not.toHaveBeenCalled();
		expect(api.saveLlmPool).not.toHaveBeenCalled();
	});
});

describe("the status keeps updating past the blocking wait (defect 3)", () => {
	const APPLY_TIMEOUT_MS = 90000;
	const BG_POLL_MS = 15000;
	const BG_POLL_MAX_MS = 600000;

	async function slowApply() {
		setPool([keyModel("openai", "gpt-4o", 0), keyModel("anthropic", "claude-sonnet-4", 1)]);
		syncStatus = { ...syncStatus, last_sync_status: "pending: provisioning", pending: true };
		vi.useFakeTimers();
		const w = mount(LlmPoolEditor);
		await vi.advanceTimersByTimeAsync(50);
		w.vm.move(0, 1);
		const done = w.vm.applyOrder();
		await vi.advanceTimersByTimeAsync(APPLY_TIMEOUT_MS + 1000);
		await done;
		return w;
	}

	it("releases at the deadline, then reports the real outcome without a reopen", async () => {
		const w = await slowApply();
		expect(w.vm.applyResult.text).toMatch(/^Still applying/);
		expect(w.vm.busy.active).toBe(false);

		const before = api.getLlmSyncStatus.mock.calls.length;
		syncStatus = { ...syncStatus, last_sync_status: "ok (restart via admin)", pending: false };
		await vi.advanceTimersByTimeAsync(BG_POLL_MS + 100);

		expect(w.vm.applyResult.text).toBe("Applied. Your agent is using it now.");
		// Exactly one poller: a stacked second watch would have read the status twice.
		expect(api.getLlmSyncStatus.mock.calls.length).toBe(before + 1);

		// ...and it stops once it has an answer.
		const after = api.getLlmSyncStatus.mock.calls.length;
		await vi.advanceTimersByTimeAsync(BG_POLL_MS * 4);
		expect(api.getLlmSyncStatus.mock.calls.length).toBe(after);
	});

	it("says a failed attempt did not apply, with Retry now, while the status is still pending", async () => {
		const w = await slowApply();
		expect(w.vm.applyResult.text).toMatch(/^Still applying/);

		syncStatus = {
			...syncStatus,
			last_sync_status: "pending: admin applying config",
			pending: true,
			attempt_error: "The AI service did not respond.",
		};
		await vi.advanceTimersByTimeAsync(BG_POLL_MS + 100);

		expect(w.text()).toContain("Couldn't apply this change.");
		expect(w.text()).not.toContain("Still applying");
		expect(w.text()).not.toContain("automatically");
		const retry = w.findAll("button").find((b) => b.text() === "Retry now");
		expect(retry).toBeTruthy();

		api.saveLlmPool.mockClear();
		syncStatus = {
			...syncStatus,
			last_sync_status: "ok (restart via admin)",
			pending: false,
			attempt_error: "",
		};
		await retry.trigger("click");
		await vi.advanceTimersByTimeAsync(1000);
		expect(api.saveLlmPool).toHaveBeenCalledTimes(1);
	});

	it("lets a fresh apply result win over the failed-attempt line", async () => {
		const w = await slowApply();
		syncStatus = {
			...syncStatus,
			last_sync_status: "pending: admin applying config",
			pending: true,
			attempt_error: "The AI service did not respond.",
		};
		await vi.advanceTimersByTimeAsync(BG_POLL_MS + 100);
		expect(w.vm.statusLine.retrying).toBe(true);

		w.vm.setApplyResult({
			kind: "failed",
			text: "Could not apply this to your agent.",
			detail: "",
		});
		expect(w.vm.statusLine.retrying).toBeFalsy();
		expect(w.vm.statusLine.kind).toBe("failed");
	});

	it("shows no retry line for a plain pending apply", async () => {
		const w = await slowApply();
		await vi.advanceTimersByTimeAsync(BG_POLL_MS + 100);
		expect(w.text()).not.toContain("Retrying automatically");
		expect(w.findAll("button").some((b) => b.text() === "Retry now")).toBe(false);
	});

	it("gives up on an apply that never settles instead of polling forever", async () => {
		const w = await slowApply();

		await vi.advanceTimersByTimeAsync(BG_POLL_MAX_MS + BG_POLL_MS);
		const bounded = api.getLlmSyncStatus.mock.calls.length;
		await vi.advanceTimersByTimeAsync(BG_POLL_MS * 10);

		expect(api.getLlmSyncStatus.mock.calls.length).toBe(bounded);
		expect(w.vm.applyResult.text).toMatch(/^Still applying/);
	});

	it("stops watching when the pane goes away", async () => {
		const w = await slowApply();
		w.unmount();

		const before = api.getLlmSyncStatus.mock.calls.length;
		await vi.advanceTimersByTimeAsync(BG_POLL_MS * 3);
		expect(api.getLlmSyncStatus.mock.calls.length).toBe(before);
	});
});

/**
 * The editor has no model list of its own: every preselected model and base URL
 * comes from the admin catalog (get_model_catalog_ui). A hand-kept copy here once
 * drifted and preselected vendor-deprecated ids, which is why it was removed.
 * With no catalog, nothing is guessed and adding or connecting stays disabled.
 */
describe("model defaults come from the admin catalog only", () => {
	it("preselects each provider's catalog api_key default", async () => {
		const w = await mountEditor();
		for (const [label, models] of Object.entries(MODEL_CATALOG_UI.api_key_models)) {
			const flagged = models.find((m) => m.is_default);
			expect(`${label}=${w.vm.providerDefaultModel(label)}`).toBe(
				`${label}=${flagged ? flagged.model_id : ""}`
			);
		}
	});

	it("snaps a row's model and base URL to the catalog when the provider is switched", async () => {
		const w = await mountEditor();
		const row = w.vm.rows[0] || (w.vm.rows.push(w.vm.newRow?.() ?? {}), w.vm.rows[0]);

		w.vm.onProviderChange(row, "DeepSeek");
		expect(row.model).toBe("deepseek-flash");
		expect(row.baseUrl).toBe("https://api.deepseek.com");

		w.vm.onProviderChange(row, "Groq");
		expect(row.model).toBe("openai/gpt-oss-120b");
		expect(row.baseUrl).toBe("https://api.groq.com/openai/v1");
	});

	it("uses whatever the admin serves, with no local list behind it", async () => {
		api.getModelCatalogUi.mockResolvedValue({
			...clone(MODEL_CATALOG_UI),
			api_key_models: {
				DeepSeek: [{ model_id: "deepseek-v9-future", label: "", is_default: true }],
			},
		});
		const w = await mountEditor();

		expect(w.vm.providerDefaultModel("DeepSeek")).toBe("deepseek-v9-future");
		// A provider the catalog does not mention gets no guessed id.
		expect(w.vm.providerDefaultModel("Groq")).toBe("");
	});

	it("an unreachable catalog guesses nothing and blocks adding and connecting", async () => {
		api.getModelCatalogUi.mockRejectedValue(new Error("admin unreachable"));
		const w = await mountEditor();

		expect(w.vm.catalogReady).toBe(false);
		expect(w.vm.providerDefaultModel("DeepSeek")).toBe("");
		expect(w.text()).toContain("Models are unavailable right now.");
		const panelBefore = JSON.stringify(w.vm.panel);
		w.vm.openAdd();
		expect(JSON.stringify(w.vm.panel)).toBe(panelBefore);
	});

	it("a row created before the catalog lands gets its defaults once it does", async () => {
		api.getModelCatalogUi.mockResolvedValueOnce({ catalog_available: false });
		const w = await mountEditor();
		const row = { ...w.vm.newRow(), provider: "DeepSeek" };
		w.vm.rows.push(row);
		expect(row.model).toBe("");

		await w.vm.loadModelCatalog();
		expect(row.model).toBe("deepseek-flash");
		expect(row.baseUrl).toBe("https://api.deepseek.com");
	});

	it("a provider or type switch waits for the catalog instead of blanking a saved row", async () => {
		api.getModelCatalogUi.mockResolvedValueOnce({ catalog_available: false });
		const w = await mountEditor();
		const saved = {
			...w.vm.newRow(),
			provider: "Groq",
			model: "openai/gpt-oss-120b",
			baseUrl: "https://api.groq.com/openai/v1",
		};
		w.vm.onProviderChange(saved, "DeepSeek");
		w.vm.pickCredType(saved, "subscription");
		expect(saved.provider).toBe("Groq");
		expect(saved.model).toBe("openai/gpt-oss-120b");
		expect(saved.baseUrl).toBe("https://api.groq.com/openai/v1");
		expect(saved.credentialType).not.toBe("subscription");
	});

	it("re-authorizing a saved account still works while the catalog is unavailable", async () => {
		// Only work that would guess a model id waits for the catalog; a row that
		// already names its model does not.
		api.getModelCatalogUi.mockRejectedValue(new Error("admin unreachable"));
		const w = await mountEditor({ singleMode: true, footerless: true });
		expect(w.vm.catalogReady).toBe(false);
		const saved = {
			_uid: 9001,
			credentialType: "subscription",
			upstream: "anthropic",
			model: "claude-opus-5",
			accounts: [],
			_connect: { loading: false, pastedUrl: "" },
		};
		api.beginClaudeCliLogin.mockResolvedValue({
			ok: true,
			data: { login_id: "login-2", authorize_url: "https://claude.com/x", expires_at: 0 },
		});
		await w.vm.startConnect(saved, null, { openTab: false });
		expect(api.beginClaudeCliLogin).toHaveBeenCalledWith("claude-opus-5");

		api.beginClaudeCliLogin.mockClear();
		await w.vm.startConnect({ ...saved, model: "" }, null, { openTab: false });
		expect(api.beginClaudeCliLogin).not.toHaveBeenCalled();
	});

	it("Retry asks the server to skip its failure backoff", async () => {
		api.getModelCatalogUi.mockResolvedValueOnce({ catalog_available: false });
		const w = await mountEditor();
		await w.vm.loadModelCatalog(true);
		expect(api.getModelCatalogUi).toHaveBeenLastCalledWith(true);
	});

	it("an empty catalog answer is treated as unavailable, and Retry recovers", async () => {
		api.getModelCatalogUi.mockResolvedValueOnce({
			...clone(MODEL_CATALOG_UI),
			catalog_available: false,
		});
		const w = await mountEditor();
		expect(w.vm.catalogReady).toBe(false);

		await w.vm.loadModelCatalog();
		expect(w.vm.catalogReady).toBe(true);
		expect(w.text()).not.toContain("Models are unavailable right now.");
	});
});

/**
 * modelSuggestionsForProvider feeds the Model combobox's options. A catalog
 * row whose label differs from its id (e.g. deepseek-flash / "Latest Flash
 * (V4.1)") must still hand back the BARE id as the value that lands in the
 * input and the row - only the dropdown row's label carries the catalog
 * label, so the id stays what gets typed, saved and sent.
 */
describe("model suggestions carry the catalog label without changing the value", () => {
	it("returns an option whose value is the bare id and whose label contains the catalog label", async () => {
		api.getModelCatalogUi.mockResolvedValue({
			api_key_models: {
				DeepSeek: [
					{ model_id: "deepseek-flash", label: "Latest Flash (V4.1)", is_default: true },
				],
			},
			subscription_models: {},
			default_models: {},
		});
		const w = await mountEditor();

		const opts = w.vm.modelSuggestionsForProvider("DeepSeek");
		const flash = opts.find((o) => o.value === "deepseek-flash");
		expect(flash).toBeTruthy();
		expect(flash.label).toContain("Latest Flash (V4.1)");
	});

	it("leaves an entry bare when its catalog label equals the id", async () => {
		api.getModelCatalogUi.mockResolvedValue({
			api_key_models: {
				DeepSeek: [
					{ model_id: "deepseek-v4-pro", label: "deepseek-v4-pro", is_default: false },
				],
			},
			subscription_models: {},
			default_models: {},
		});
		const w = await mountEditor();

		const opts = w.vm.modelSuggestionsForProvider("DeepSeek");
		const pro = opts.find((o) => o.value === "deepseek-v4-pro");
		expect(pro.label).toBe("deepseek-v4-pro");
	});

	it("upgrades a preset-derived bare entry when the catalog later labels the same id", async () => {
		// Presets-derived suggestions have no label. If a labelled catalog row
		// shares an id with one, the label must win rather than be deduped away.
		api.getPresetCatalog.mockResolvedValue([
			{
				key: "deepseek-only",
				kind: "single_vendor",
				models: [
					{ provider: "deepseek", model: "deepseek-flash" },
					{ provider: "deepseek", model: "deepseek-v4-pro" },
				],
			},
		]);
		api.getModelCatalogUi.mockResolvedValue({
			api_key_models: {
				DeepSeek: [
					{ model_id: "deepseek-flash", label: "Latest Flash (V4.1)", is_default: true },
				],
			},
			subscription_models: {},
			default_models: {},
		});
		const w = await mountEditor();

		const opts = w.vm.modelSuggestionsForProvider("DeepSeek");
		// The preset loop reached this provider (proven by its OTHER id staying
		// bare), so the single match below is the labelled catalog row winning
		// the dedup, not the preset never having pushed deepseek-flash at all.
		const untouched = opts.find((o) => o.value === "deepseek-v4-pro");
		expect(untouched).toEqual({ value: "deepseek-v4-pro", label: "deepseek-v4-pro" });
		const matches = opts.filter((o) => o.value === "deepseek-flash");
		expect(matches).toHaveLength(1);
		expect(matches[0].label).toContain("Latest Flash (V4.1)");
	});
});

// jarvis#714: the "Last sync failed" pill had no retry. resync() re-pushes the
// unchanged pool through the same save_llm_pool round trip applyOrder already
// uses for an order-only change - jarvis_settings.py's _pool_sync_is_redundant
// treats an unchanged re-save after a failed sync as the retry lever, so this
// is wiring to an existing endpoint, not new backend behaviour.
describe("resync retries a failed sync (jarvis#714)", () => {
	it("re-sends the unchanged pool and clears the failed pill on success", async () => {
		setPool([keyModel("openai", "gpt-4o", 0)]);
		syncStatus = { ...syncStatus, last_sync_status: "failed: fleet returned 502" };
		const w = await mountEditor();

		expect(w.vm.statusLine.kind).toBe("failed");

		syncStatus = { ...syncStatus, last_sync_status: "ok (restart via admin)" };
		await w.vm.resync();
		await idle();

		expect(api.saveLlmPool).toHaveBeenCalledTimes(1);
		expect(savedModels().map((m) => m.model)).toEqual(["gpt-4o"]);
		expect(w.vm.statusLine.kind).toBe("ok");
	});

	it("does nothing while a reorder is still unapplied", async () => {
		setPool([keyModel("openai", "gpt-4o", 0), keyModel("anthropic", "claude-sonnet-4", 1)]);
		syncStatus = { ...syncStatus, last_sync_status: "failed: fleet returned 502" };
		const w = await mountEditor();

		w.vm.move(0, 1);
		expect(w.vm.orderDirty).toBe(true);
		await w.vm.resync();
		await idle();

		expect(api.saveLlmPool).not.toHaveBeenCalled();
	});

	it("does nothing while the add/edit panel is open", async () => {
		// A resync mid-edit would submit whatever is half-typed in the open panel
		// instead of leaving it for the customer to finish (review round 1: the
		// orderDirty guard above had a test, this sibling guard did not).
		setPool([keyModel("openai", "gpt-4o", 0)]);
		syncStatus = { ...syncStatus, last_sync_status: "failed: fleet returned 502" };
		const w = await mountEditor();

		w.vm.openAdd();
		expect(w.vm.panel.open).toBe(true);
		await w.vm.resync();
		await idle();

		expect(api.saveLlmPool).not.toHaveBeenCalled();
	});
});

/**
 * The Test button on an API-key row: which credential it may use (#679) and
 * what it is allowed to call a failure (#680).
 *
 * Both are driven through the real component - mount, open the real edit panel,
 * call the real click handler - because both defects are about what the editor
 * decides, not about what the probe endpoint returns. keyModel() already builds
 * the exact production state #679 lives in: has_key true from the server, and
 * therefore apiKey "" in the row, since get_llm_config never returns a secret.
 */
describe("Test button: stored key (#679)", () => {
	async function openEditOnKeyRow() {
		setPool([keyModel("openai", "gpt-4o", 0)]);
		const w = await mountEditor();
		w.vm.openEdit(0);
		await idle();
		return w;
	}

	it("is enabled on a saved row whose key was never re-typed", async () => {
		const w = await openEditOnKeyRow();
		const row = w.vm.rows[0];
		// The production state: the server said has_key, so nothing is typed.
		expect(row.hasKey).toBe(true);
		expect(row.apiKey).toBe("");

		expect(w.vm.testBlockedReason(row)).toBe("");
	});

	it("tests a changed base URL against the stored key, without it in the request", async () => {
		const w = await openEditOnKeyRow();
		const row = w.vm.rows[0];
		row.baseUrl = "https://gateway.example.com/v1"; // the only edit, per #679
		await idle();
		api.testLlmApiKey.mockResolvedValue({ ok: true, verdict: "pass", checks: [], caveat: "" });

		await w.vm.testApiKeyRow(row);
		await idle();

		const sent = api.testLlmApiKey.mock.calls[0][0];
		expect(sent.base_url).toBe("https://gateway.example.com/v1");
		// The server loads the key itself; the browser never holds or sends it.
		expect(sent.use_stored_key).toBeTruthy();
		expect(sent.api_key).toBe("");
	});

	it("still blocks a brand new row, and says why", async () => {
		setPool([]);
		const w = await mountEditor();
		w.vm.openAdd();
		const row = w.vm.rows[w.vm.rows.length - 1];
		row.credentialType = "api_key";
		row.provider = "OpenAI";
		row.model = "gpt-4o";
		await idle();

		expect(row.hasKey).toBe(false);
		expect(w.vm.testBlockedReason(row)).toBe("Enter an API key to test");
	});

	it("stops using the stored key once the provider is switched", async () => {
		// The stored key belongs to the OLD provider's credential, so it is not a
		// usable credential for the new one and the button must go back to asking.
		const w = await openEditOnKeyRow();
		const row = w.vm.rows[0];
		w.vm.onProviderChange(row, "Anthropic");
		await idle();

		expect(row.hasKey).toBe(false);
		expect(w.vm.usesStoredKey(row)).toBe(false);
		expect(w.vm.testBlockedReason(row)).toBe("Enter an API key to test");
	});
});

describe("Test button: an unreachable endpoint is not a failure (#680)", () => {
	async function runTestWith(res) {
		setPool([keyModel("openai", "gpt-4o", 0)]);
		const w = await mountEditor();
		w.vm.openEdit(0);
		await idle();
		api.testLlmApiKey.mockResolvedValue(res);
		await w.vm.testApiKeyRow(w.vm.rows[0]);
		await idle();
		return w;
	}

	it("renders a container-only endpoint neutrally, not in red", async () => {
		// The #680 repro: host.docker.internal answers 200 inside the container and
		// does not resolve from the bench. The customer must not see a blocker.
		const w = await runTestWith({
			ok: false,
			verdict: "unverified",
			checks: [
				{
					check: "probe_request",
					ok: false,
					detail: "This bench could not resolve that hostname.",
				},
			],
			caveat: "Nothing reached the provider, so this is not a verdict on your key.",
		});

		const status = w.find(".jv-status");
		expect(status.exists()).toBe(true);
		expect(status.classes()).toContain("jv-status-warn");
		expect(status.classes()).not.toContain("jv-status-bad");
		expect(status.text()).toContain("Could not test from here.");
		expect(status.text()).not.toContain("Test failed.");
	});

	it("still renders a real provider rejection in red", async () => {
		// The guard on the above: a provider that ANSWERED and said no is a real
		// failure, and softening that would trade one lie for another.
		const w = await runTestWith({
			ok: false,
			verdict: "fail",
			checks: [
				{
					check: "probe_request",
					ok: false,
					detail: "HTTP 401: Incorrect API key provided.",
				},
			],
			caveat: "",
		});

		const status = w.find(".jv-status");
		expect(status.classes()).toContain("jv-status-bad");
		expect(status.text()).toContain("Test failed.");
		expect(status.text()).toContain("Incorrect API key provided.");
	});

	it("does not let an unreachable endpoint unlock the onboarding gate", async () => {
		// singleModeCanStart requires a PASS for a typed key. "unverified" is not one:
		// a typo'd public host fails DNS exactly like a container-only host does.
		setPool([]);
		const w = await mountEditor({ modes: ["quick"] });
		const row = w.vm.rows[0];
		row.credentialType = "api_key";
		row.provider = "OpenAI";
		row.model = "gpt-4o";
		row.apiKey = "sk-typed";
		row.baseUrl = "https://api.openai.com/v1";
		await idle();
		api.testLlmApiKey.mockResolvedValue({
			ok: false,
			verdict: "unverified",
			checks: [{ check: "probe_request", ok: false, detail: "could not resolve" }],
			caveat: "",
		});

		await w.vm.testSingleModeRow();
		await idle();

		expect(w.vm.smTest.passIdentity).toBe("");
		expect(w.vm.singleModeCanStart).toBe(false);
	});
});

/**
 * Two states that only became reachable once #679 made a stored key testable and
 * #680 added a third verdict. Both are places where the screen would contradict
 * itself: an amber "nothing is broken" note next to a save that silently refuses,
 * and a red hard failure next to an enabled Start chatting.
 */
describe("the verdict and the surrounding controls agree", () => {
	it("an unreachable endpoint does not silently cancel Connect", async () => {
		// The probe result says "saving is still the way to apply it". If Connect
		// then returns without saving and without a message, the customer is stuck
		// with no path forward at all.
		setPool([]);
		const w = await mountEditor();
		w.vm.openAdd();
		const row = w.vm.rows[w.vm.rows.length - 1];
		w.vm.setCredType(row, "api_key");
		row.provider = "OpenAI-Compatible";
		row.model = "gpt-4o";
		row.apiKey = "sk-typed";
		row.baseUrl = "https://vpn-only.example.com/v1"; // not container-only by shape
		await idle();
		api.testLlmApiKey.mockResolvedValue({
			ok: false,
			verdict: "unverified",
			checks: [{ check: "probe_request", ok: false, detail: "could not resolve" }],
			caveat: "",
		});

		await w.vm.connectApiKeyRow(row);
		await idle();

		expect(api.saveLlmPool).toHaveBeenCalled();
	});

	it("a real rejection still cancels Connect", async () => {
		setPool([]);
		const w = await mountEditor();
		w.vm.openAdd();
		const row = w.vm.rows[w.vm.rows.length - 1];
		w.vm.setCredType(row, "api_key");
		row.provider = "OpenAI";
		row.model = "gpt-4o";
		row.apiKey = "sk-bad";
		row.baseUrl = "https://api.openai.com/v1";
		await idle();
		api.testLlmApiKey.mockResolvedValue({
			ok: false,
			verdict: "fail",
			checks: [{ check: "probe_request", ok: false, detail: "HTTP 401" }],
			caveat: "",
		});

		await w.vm.connectApiKeyRow(row);
		await idle();

		expect(api.saveLlmPool).not.toHaveBeenCalled();
	});

	it("a failed test on a saved key blocks Start chatting", async () => {
		// The returning customer whose stored key was revoked. Before #679 this row
		// could not be tested at all, so a red result next to an enabled Start was
		// impossible; now it has to be handled.
		setPool([keyModel("openai", "gpt-4o", 0)]);
		const w = await mountEditor({ modes: ["quick"] });
		const row = w.vm.rows[0];
		expect(row.hasKey).toBe(true);
		expect(row.apiKey).toBe("");
		expect(w.vm.singleModeCanStart).toBe(true); // stored key, nothing probed yet

		api.testLlmApiKey.mockResolvedValue({
			ok: false,
			verdict: "fail",
			checks: [{ check: "probe_request", ok: false, detail: "HTTP 401: revoked" }],
			caveat: "",
		});
		await w.vm.testSingleModeRow();
		await idle();

		expect(w.vm.singleModeCanStart).toBe(false);
		expect(w.vm.startBlockedReason).toBe(
			"That test failed. Update the settings above to continue."
		);
	});

	it("an unreachable endpoint does not block Start chatting on a saved key", async () => {
		// The guard on the above: "unverified" is not a rejection, so it must not
		// take away a path that a stored key already earned.
		setPool([keyModel("openai", "gpt-4o", 0)]);
		const w = await mountEditor({ modes: ["quick"] });
		api.testLlmApiKey.mockResolvedValue({
			ok: false,
			verdict: "unverified",
			checks: [{ check: "probe_request", ok: false, detail: "could not resolve" }],
			caveat: "",
		});
		await w.vm.testSingleModeRow();
		await idle();

		expect(w.vm.singleModeCanStart).toBe(true);
		expect(w.vm.startBlockedReason).toBe("");
	});
});

/**
 * Two ChatGPT subscriptions used to render as identical collapsed rows: the same
 * "Subscription · OpenAI" chip and the same model id, with no way to tell which
 * account is which. accountLabel() falls all the way to a generic "Account
 * connected" for accounts with neither a label nor an email (the pre-fix accounts
 * this bug is about), so the row template needs its own per-account fallback -
 * this covers both halves: the label logic and what the row actually renders.
 */
describe("a subscription row's collapsed account identity (jarvis account-name bug)", () => {
	it("gives two label-less, email-less accounts distinct identifiers via accountLabel()", async () => {
		// Real refs are secrets.token_hex(8): lowercase hex. The fallback shows the last
		// 6 chars of the ref (lowercase, matching the server-side Kimi convention), so
		// two refs that differ within their last 6 render as distinct labels.
		setPool([
			subModel("gpt-5", 0, [
				account("SUB_aaaaaaaaabcd", ""),
				account("SUB_bbbbbbbbef01", ""),
			]),
		]);
		const w = await mountEditor();

		// accountLabel is a <script setup> binding, not part of defineExpose - reachable
		// through the component's setupState the way @vue/test-utils exposes it on `vm`.
		const [a, b] = w.vm.rows[0].accounts;
		expect(w.vm.accountLabel(a)).toBe("Account aaabcd");
		expect(w.vm.accountLabel(b)).toBe("Account bbef01");
		expect(w.vm.accountLabel(a)).not.toBe(w.vm.accountLabel(b));
	});

	it("renders two distinct account identifiers for two label-less, email-less accounts", async () => {
		setPool([
			subModel("gpt-5", 0, [
				account("SUB_aaaaaaaaabcd", ""),
				account("SUB_bbbbbbbbef01", ""),
			]),
		]);
		const w = await mountEditor();

		// 2+ accounts now expand into sub-rows instead of a "+1 more" collapsed chip -
		// see the "grouped subscription rows" describe block below for the full
		// model-row/sub-row shape this replaced.
		expect(w.find(".jv-flist-acct").exists()).toBe(false);
		const emails = w.findAll(".jv-flist-subrow-email");
		expect(emails).toHaveLength(2);
		expect(emails[0].text()).toBe("Account aaabcd");
		expect(emails[1].text()).toBe("Account bbef01");
	});

	it("shows the real email when the account has one", async () => {
		setPool([subModel("gpt-5", 0, [account("SUB_aaaaaaaaabcd", "a@example.com")])]);
		const w = await mountEditor();

		const chip = w.find(".jv-flist-acct");
		expect(chip.exists()).toBe(true);
		expect(chip.text()).toBe("a@example.com");
	});

	it("never surfaces the raw SUB_<hex> token, and shows the last 6 chars of the ref", async () => {
		setPool([subModel("gpt-5", 0, [account("SUB_aaaaaaaaabcd", "")])]);
		const w = await mountEditor();

		const chip = w.find(".jv-flist-acct");
		expect(chip.text()).toBe("Account aaabcd");
		expect(chip.text()).not.toContain("SUB_");
	});
});

/**
 * A pooled subscription's accounts as grouped sub-rows. 0/1-account rows stay the
 * plain single row unchanged (the common case); 2+ accounts expand into a model row
 * plus one sub-row per account, each with its own Disconnect wired to the same
 * removeAccount() the Edit panel's account chips already use.
 */
describe("grouped subscription rows (2+ accounts)", () => {
	it("renders exactly one row and no sub-rows for a 1-account subscription", async () => {
		setPool([subModel("gpt-5", 0, [account("SUB_a", "solo@x.com")])]);
		const w = await mountEditor();

		expect(w.findAll(".jv-flist-row")).toHaveLength(1);
		expect(w.findAll(".jv-flist-subrow")).toHaveLength(0);
		expect(w.find(".jv-flist-acct").text()).toBe("solo@x.com");
	});

	it("renders a model row plus one sub-row per account for a 2-account subscription", async () => {
		setPool([
			subModel("gpt-5", 0, [
				account("SUB_a", "devhub@aerele.in"),
				account("SUB_b", "backup@aerele.in"),
			]),
		]);
		const w = await mountEditor();

		// The model row itself: no account chip, no "+N more".
		expect(w.findAll(".jv-flist-row--grouped")).toHaveLength(1);
		expect(w.find(".jv-flist-acct").exists()).toBe(false);

		const subrows = w.findAll(".jv-flist-subrow");
		expect(subrows).toHaveLength(2);
		const emails = w.findAll(".jv-flist-subrow-email");
		expect(emails[0].text()).toBe("devhub@aerele.in");
		expect(emails[1].text()).toBe("backup@aerele.in");

		const orders = w.findAll(".jv-flist-subrow-order");
		expect(orders[0].text()).toBe("primary");
		expect(orders[1].text()).toBe("backup");
	});

	it("wires a sub-row's Disconnect to removeAccount with that account's index", async () => {
		setPool([
			subModel("gpt-5", 0, [
				account("SUB_a", "devhub@aerele.in"),
				account("SUB_b", "backup@aerele.in"),
			]),
			keyModel("openai", "gpt-4o", 1),
		]);
		const w = await mountEditor();
		const spy = vi.spyOn(w.vm, "removeAccount").mockResolvedValue();

		const disconnectBtns = w
			.findAll(".jv-flist-subrow .jv-pool-disc")
			.filter((b) => b.text() === "Disconnect");
		expect(disconnectBtns).toHaveLength(2);

		await disconnectBtns[1].trigger("click");
		expect(spy).toHaveBeenCalledTimes(1);
		expect(spy.mock.calls[0][1]).toBe(1);
		expect(spy.mock.calls[0][0]).toMatchObject({ _uid: w.vm.rows[0]._uid });
	});

	// Regression: the grouped model row briefly shipped with only Up/Down/Edit/
	// Reconnect, losing the ungrouped row's single-click whole-model Remove. Without
	// it, tearing down a 2+-account model required Disconnecting every sub-row one
	// at a time (N confirm+apply round-trips, and a partial state if the customer
	// stopped part-way). Remove and the per-account Disconnect must coexist: this
	// only asserts the model-row Remove wires to remove(i), not that it replaces
	// the sub-row Disconnect (covered above).
	it("renders a Remove on the model row that calls remove with the row index", async () => {
		setPool([
			subModel("gpt-5", 0, [
				account("SUB_a", "devhub@aerele.in"),
				account("SUB_b", "backup@aerele.in"),
			]),
			keyModel("openai", "gpt-4o", 1),
		]);
		const w = await mountEditor();
		const spy = vi.spyOn(w.vm, "remove").mockResolvedValue();

		const modelRow = w.find(".jv-flist-row--grouped");
		const removeBtn = modelRow
			.findAll(".jv-pool-disc")
			.find((b) => b.text() === "Remove" || b.text() === "Disconnect");
		expect(removeBtn).toBeTruthy();

		await removeBtn.trigger("click");
		expect(spy).toHaveBeenCalledTimes(1);
		expect(spy).toHaveBeenCalledWith(0);
	});
});

describe("subscription source chip labels the real provider", () => {
	it("maps each upstream to its provider, not always OpenAI", async () => {
		const w = await mountEditor();
		const chip = (upstream) => w.vm.sourceChip({ credentialType: "subscription", upstream });
		expect(chip("openai")).toBe("Subscription · OpenAI");
		expect(chip("xai")).toBe("Subscription · xAI Grok");
		expect(chip("kimi")).toBe("Subscription · Kimi (Moonshot)");
		// an unknown upstream must never fall back to a wrong vendor
		expect(chip("someday")).toBe("Subscription · someday");
	});
});

describe("Kimi sign-in is not offered for a new connection", () => {
	it("leaves Kimi out of the provider options but keeps its label for a saved row", async () => {
		const w = await mountEditor();
		expect(w.vm.upstreamLabels).toEqual(["OpenAI", "Anthropic", "xAI Grok"]);
		expect(w.vm.OFFERED_UPSTREAMS.map((o) => o.value)).not.toContain("kimi");
		// a saved Kimi row still reads as Kimi, in its label and its chip
		expect(w.vm.upstreamLabelOf("kimi")).toBe("Kimi (Moonshot)");
		expect(w.vm.upstreamValueOf("Kimi (Moonshot)")).toBe("kimi");
	});

	it("points the customer to a membership key through OpenAI-Compatible", async () => {
		const w = await mountEditor();
		expect(w.vm.KIMI_KEY_HINT).toContain("https://api.kimi.com/coding/v1");
		expect(w.vm.KIMI_KEY_HINT).toContain("kimi-for-coding");
		expect(w.vm.KIMI_KEY_HINT).toContain("OpenAI-Compatible");
	});
});

describe("row logo matches the row's own provider (jarvis: AI-models row icon bug)", () => {
	// seedRows() backfills a UI-only `upstream` field onto every row (subscription
	// rows need it), defaulting to "openai" when a row has no accounts to read it
	// from - which api-key rows never do. ProviderLogo gives that `upstream` prop
	// priority over `provider`, so every api-key row rendered the OpenAI mark
	// regardless of its actual provider. The fix scopes `:upstream` to subscription
	// rows only at the two row-render call sites; this asserts through the real
	// row template, not ProviderLogo in isolation, so it would have caught the bug.
	it("shows the anthropic mark on an anthropic api-key row, not openai's", async () => {
		setPool([
			subModel("gpt-5.5", 0, [account("SUB_a", "a@x.com")]),
			keyModel("anthropic", "claude-sonnet-5", 1),
		]);
		const w = await mountEditor();

		const rows = w.findAll(".jv-flist-row");
		const subRow = rows.find((r) => r.text().includes("Subscription · OpenAI"));
		const apiKeyRow = rows.find((r) => r.text().includes("API key · Anthropic"));
		expect(subRow).toBeTruthy();
		expect(apiKeyRow).toBeTruthy();

		expect(subRow.find('[role="img"]').attributes("aria-label")).toBe("OpenAI logo");
		expect(apiKeyRow.find('[role="img"]').attributes("aria-label")).toBe("Anthropic logo");
	});
});

describe("Claude sign-in", () => {
	// CLAUDE-LOGIN-CONTRACT.md: Claude has no token to paste. startConnect opens
	// the official Claude CLI's own sign-in (relayed through beginClaudeCliLogin)
	// and finishConnect submits the pasted code (completeClaudeCliLogin), the same
	// bare-code paste xAI uses.
	function claudeRow(connectOverrides = {}) {
		return {
			credentialType: "subscription",
			upstream: "anthropic",
			model: "claude-opus-5",
			accounts: [],
			_connect: { loading: false, pastedUrl: "", ...connectOverrides },
		};
	}

	it("Open sign-in stores the authorize URL and login id, and switches to the code paste step", async () => {
		const w = await mountEditor({ singleMode: true, footerless: true });
		const row = claudeRow();
		api.beginClaudeCliLogin.mockResolvedValue({
			ok: true,
			data: {
				login_id: "login-1",
				authorize_url: "https://claude.com/cai/oauth/authorize?code=true",
				expires_at: 0,
			},
		});
		await w.vm.startConnect(row, null, { openTab: false });
		expect(api.beginClaudeCliLogin).toHaveBeenCalledWith("claude-opus-5");
		expect(api.beginPoolAccountSignin).not.toHaveBeenCalled();
		expect(row._connect.loginId).toBe("login-1");
		expect(row._connect.authorizeUrl).toBe("https://claude.com/cai/oauth/authorize?code=true");
		// Claude is treated like a code_only_paste provider (same as xAI): a bare
		// code, never a callback URL.
		expect(w.vm.isCodeOnlyPaste(row.upstream)).toBe(true);
		expect(w.vm.pasteTitle(row.upstream)).toBe("Paste the code");
	});

	it("an invalid code keeps the panel open with an error and places no account", async () => {
		const w = await mountEditor({ singleMode: true, footerless: true });
		const row = claudeRow({
			loginId: "login-1",
			authorizeUrl: "https://claude.com/x",
			pastedUrl: "bad",
		});
		api.completeClaudeCliLogin.mockResolvedValue({
			ok: false,
			error: {
				code: "invalid_code",
				message:
					"The sign-in code was not accepted. Copy the full code from the sign-in page, paste it here, then try again.",
			},
		});
		await w.vm.finishConnect(row);
		expect(row.accounts).toHaveLength(0);
		expect(row._connect.loading).toBe(false);
		expect(row._connect.error).toMatch(/sign-in code was not accepted/i);
	});

	it("success places one connected account with the code never retained", async () => {
		const w = await mountEditor({ singleMode: true, footerless: true });
		const row = claudeRow({
			loginId: "login-1",
			authorizeUrl: "https://claude.com/x",
			pastedUrl: "the-pasted-code-1234",
		});
		api.completeClaudeCliLogin.mockResolvedValue({
			ok: true,
			data: {
				capture_id: "capture-test",
				account_ref: "CLAUDE_test",
				upstream: "anthropic",
				label: "Claude subscription",
				account_email: "me@example.com",
			},
		});
		await w.vm.finishConnect(row);
		expect(api.completeClaudeCliLogin).toHaveBeenCalledWith("login-1", "the-pasted-code-1234");
		expect(row.accounts).toHaveLength(1);
		expect(row.accounts[0].account_ref).toBe("CLAUDE_test");
		expect(row.accounts[0].capture_id).toBe("capture-test");
		expect(JSON.stringify(row.accounts)).not.toContain("the-pasted-code-1234");
	});
});

describe("Anthropic subscription save", () => {
	it("saves Anthropic as a fallback after sign-in", async () => {
		setPool([subModel("gpt-5.6-terra", 0, [account("SUB_existing", "test@example.com")])]);
		const w = await mountEditor();
		w.vm.openAdd();
		const row = w.vm.rows[w.vm.rows.length - 1];
		w.vm.setCredType(row, "subscription");
		row.upstream = "anthropic";
		w.vm.onUpstreamChange(row);
		w.vm.llmMode = "custom";
		api.beginClaudeCliLogin.mockResolvedValue({
			ok: true,
			data: { login_id: "login-1", authorize_url: "https://claude.com/x", expires_at: 0 },
		});
		await w.vm.startConnect(row, null, { openTab: false });
		row._connect.pastedUrl = "the-pasted-code-1234";
		api.completeClaudeCliLogin.mockResolvedValue({
			ok: true,
			data: {
				capture_id: "capture-claude",
				account_ref: "CLAUDE_new",
				upstream: "anthropic",
				label: "Claude subscription",
			},
		});
		await w.vm.finishConnect(row);
		await idle();
		expect(api.saveLlmPool).toHaveBeenCalledTimes(1);
		expect(savedModels()[1].provider).toBe("Anthropic");
		expect(savedModels()[1].subscription.accounts[0].capture_id).toBe("capture-claude");
		expect(w.text()).toContain("Subscription · Anthropic");
		expect(w.text()).not.toContain("Choose a provider for your chat subscription.");
		expect(w.vm.upstreamLabelOf("anthropic")).toBe("Anthropic");
	});
});

describe("saved Anthropic subscription flows", () => {
	const claude = (order = 1) =>
		subModel("claude-opus-5", order, [
			{
				upstream: "anthropic",
				account_ref: "CLAUDE_stored",
				label: "Claude subscription",
			},
		]);
	const codex = () => subModel("gpt-5.6-terra", 0, [account("SUB_stored", "test@example.com")]);
	const apiKey = () => keyModel("anthropic", "claude-sonnet-5", 0);

	it.each(["codex", "api_key"])(
		"applies both orders with %s and retains stored credentials",
		async (kind) => {
			setPool([kind === "codex" ? codex() : apiKey(), claude()]);
			const w = await mountEditor();
			for (let n = 0; n < 2; n++) {
				w.vm.move(0, 1);
				await w.vm.applyOrder();
				await idle();
				const models = savedModels();
				const c = models.find((m) => m.model === "claude-opus-5");
				expect(c.provider).toBe("Anthropic");
				expect(c.subscription.accounts).toEqual([
					{
						upstream: "anthropic",
						account_ref: "CLAUDE_stored",
						label: "Claude subscription",
						capture_id: "",
					},
				]);
				expect(models[0].model).toBe(
					n === 0
						? "claude-opus-5"
						: kind === "codex"
						? "gpt-5.6-terra"
						: "claude-sonnet-5"
				);
				expect(w.vm.orderDirty).toBe(false);
				expect(w.vm.busy.active).toBe(false);
			}
			expect(api.saveLlmPool).toHaveBeenCalledTimes(2);
		}
	);

	it("reconnect replaces the stored Claude account without duplicating the row", async () => {
		setPool([codex(), claude()]);
		const w = await mountEditor();
		w.vm.quickReconnect(1);
		const row = w.vm.panelRow;
		api.beginClaudeCliLogin.mockResolvedValue({
			ok: true,
			data: { login_id: "login-2", authorize_url: "https://claude.com/x", expires_at: 0 },
		});
		await w.vm.startConnect(row, row._connect.reconnectIdx, { openTab: false });
		row._connect.pastedUrl = "the-pasted-code-5678";
		api.completeClaudeCliLogin.mockResolvedValue({
			ok: true,
			data: {
				capture_id: "capture-reconnect",
				account_ref: "CLAUDE_reconnected",
				upstream: "anthropic",
				label: "Claude subscription",
			},
		});
		await w.vm.finishConnect(row);
		await idle();
		expect(savedModels()).toHaveLength(2);
		expect(savedModels()[1].provider).toBe("Anthropic");
		expect(savedModels()[1].subscription.accounts).toHaveLength(1);
		expect(savedModels()[1].subscription.accounts[0].capture_id).toBe("capture-reconnect");
		expect(api.beginPoolAccountSignin).not.toHaveBeenCalled();
		expect(api.beginClaudeCliLogin).toHaveBeenCalled();
	});

	it("editing a Claude model preserves its stored account", async () => {
		setPool([codex(), claude()]);
		const w = await mountEditor();
		w.vm.openEdit(1);
		w.vm.panelRow.model = "claude-sonnet-5";
		await w.vm.runApply();
		await idle();
		expect(savedModels()[1].provider).toBe("Anthropic");
		expect(savedModels()[1].model).toBe("claude-sonnet-5");
		expect(savedModels()[1].subscription.accounts[0].account_ref).toBe("CLAUDE_stored");
	});

	it("failed sign-in preserves the connected account and does not save", async () => {
		setPool([codex(), claude()]);
		const w = await mountEditor();
		w.vm.quickReconnect(1);
		const row = w.vm.panelRow;
		api.beginClaudeCliLogin.mockResolvedValue({
			ok: true,
			data: { login_id: "login-3", authorize_url: "https://claude.com/x", expires_at: 0 },
		});
		await w.vm.startConnect(row, row._connect.reconnectIdx, { openTab: false });
		row._connect.pastedUrl = "the-pasted-code-9999";
		api.completeClaudeCliLogin.mockRejectedValueOnce(new Error("sign-in unavailable"));
		await w.vm.finishConnect(row);
		expect(api.saveLlmPool).not.toHaveBeenCalled();
		expect(row.accounts[0].account_ref).toBe("CLAUDE_stored");
		expect(row._connect.loading).toBe(false);
		expect(w.vm.busy.active).toBe(false);
	});

	it("onboarding saves a stored Claude account with the correct provider", async () => {
		setPool([claude(0)]);
		const w = await mountEditor({ singleMode: true, footerless: true });
		expect((await w.vm.save()).ok).toBe(true);
		expect(savedModels()[0].provider).toBe("Anthropic");
	});

	it("removing ChatGPT preserves Claude as the only model", async () => {
		setPool([codex(), claude()]);
		const w = await mountEditor();
		await w.vm.remove(0);
		await idle();
		expect(savedModels()).toHaveLength(1);
		expect(savedModels()[0].provider).toBe("Anthropic");
		expect(api.disconnectLlm).not.toHaveBeenCalled();
	});

	it("removing Claude preserves ChatGPT", async () => {
		setPool([codex(), claude()]);
		const w = await mountEditor();
		await w.vm.remove(1);
		await idle();
		expect(savedModels()).toHaveLength(1);
		expect(savedModels()[0].provider).toBe("OpenAI");
	});

	it("disconnects the final Claude model through the disconnect endpoint", async () => {
		setPool([claude(0)]);
		const w = await mountEditor();
		await w.vm.remove(0);
		await idle();
		expect(api.disconnectLlm).toHaveBeenCalledTimes(1);
		expect(api.saveLlmPool).not.toHaveBeenCalled();
	});

	it("a failed reorder releases the overlay and retains both stored accounts", async () => {
		setPool([codex(), claude()]);
		const w = await mountEditor();
		api.saveLlmPool.mockRejectedValueOnce(new Error("save unavailable"));
		w.vm.move(0, 1);
		await w.vm.applyOrder();
		expect(w.vm.busy.active).toBe(false);
		expect(w.vm.applyResult.kind).toBe("failed");
		expect(w.vm.rows.flatMap((r) => r.accounts.map((a) => a.account_ref))).toEqual([
			"SUB_stored",
			"CLAUDE_stored",
		]);
	});

	it("rejects Claude between Codex and an API fallback before saving", async () => {
		setPool([codex(), claude(), keyModel("openai", "gpt-4o", 2)]);
		const w = await mountEditor();
		await w.vm.save();
		expect(api.saveLlmPool).not.toHaveBeenCalled();
		expect(w.text()).toContain("Keep it first or last");
	});
});

describe("first load paints once (settings loading flicker)", () => {
	it("shows no empty state and no Add button before the pool has loaded", async () => {
		const cfg = deferred();
		api.getLlmConfig.mockImplementation(() => cfg.promise);
		const w = mount(LlmPoolEditor, { props: { editable: true } });
		await idle();

		expect(w.vm.loaded).toBe(false);
		expect(w.find(".jv-flist-empty").exists()).toBe(false);
		expect(w.text()).not.toContain("No models yet");
		expect(w.text()).not.toContain("Loading models");
		expect(w.find(".jv-flist-addbtn").exists()).toBe(false);

		cfg.resolve(clone(serverPool));
		await idle();

		// The box's words depend on the sync status (an "Applied" pill here, since
		// the fake server reports ok), so check the box itself, not its text.
		expect(w.vm.loaded).toBe(true);
		expect(w.find(".jv-flist-empty").exists()).toBe(true);
		expect(w.find(".jv-flist-addbtn").attributes("disabled")).toBeUndefined();
	});

	it("still finishes loading when the pool fetch fails", async () => {
		api.getLlmConfig.mockRejectedValueOnce(new Error("network"));
		const w = await mountEditor({ editable: true });

		expect(w.vm.loaded).toBe(true);
		expect(w.text()).toContain("Retry");
	});

	// Guard: onboarding has no host spinner, so it keeps its own line.
	it("keeps the onboarding 'Loading models' line while the catalog loads", async () => {
		const cat = deferred();
		api.getModelCatalogUi.mockImplementation(() => cat.promise);
		const w = await mountEditor({ editable: true, modes: ["quick"], footerless: true });

		expect(w.text()).toContain("Loading models");

		cat.resolve(clone(MODEL_CATALOG_UI));
		await idle();
		expect(w.text()).not.toContain("Loading models");
	});

	// Every save reseeds through load(), which refetches the catalog. That refetch
	// must swap in place: no "Loading models" line and no faded Add button.
	it("does not flash 'Loading models' or fade Add on a reload after the first load", async () => {
		setPool([keyModel("openai", "gpt-4o", 0)]);
		const w = await mountEditor({ editable: true });
		const cat = deferred();
		api.getModelCatalogUi.mockImplementation(() => cat.promise);

		w.vm.load();
		await idle();

		expect(w.vm.catalogState).toBe("ready");
		expect(w.text()).not.toContain("Loading models");
		expect(w.find(".jv-flist-addbtn").attributes("disabled")).toBeUndefined();
		cat.resolve(clone(MODEL_CATALOG_UI));
		await idle();
	});
});

describe("load() starts its fetches together", () => {
	it("asks for the catalog, sync status and presets without waiting for the pool", async () => {
		api.getLlmConfig.mockImplementation(() => new Promise(() => {}));
		mount(LlmPoolEditor, { props: { editable: true } });
		await idle();

		expect(api.getModelCatalogUi).toHaveBeenCalledTimes(1);
		expect(api.getLlmSyncStatus).toHaveBeenCalledTimes(1);
		expect(api.getPresetCatalog).toHaveBeenCalledTimes(1);
	});

	it("still gives a blank onboarding row its default model when the catalog lands first", async () => {
		const cfg = deferred();
		api.getLlmConfig.mockImplementation(() => cfg.promise);
		const w = mount(LlmPoolEditor, {
			props: { editable: true, modes: ["quick"], footerless: true },
		});
		await idle();
		expect(w.vm.catalogReady).toBe(true);

		cfg.resolve(clone(serverPool)); // empty pool: onboarding seeds one blank row
		await idle();

		expect(w.vm.rows).toHaveLength(1);
		expect((w.vm.rows[0].model || "").trim()).not.toBe("");
		expect(w.vm.loaded).toBe(true);
	});

	it("does not fetch presets in onboarding", async () => {
		await mountEditor({ editable: true, modes: ["quick"], footerless: true });
		expect(api.getPresetCatalog).not.toHaveBeenCalled();
	});

	it("keeps the last preset list when the preset fetch fails", async () => {
		api.getPresetCatalog.mockImplementationOnce(async () => [{ name: "p1" }]);
		const w = await mountEditor({ editable: true });
		api.getPresetCatalog.mockRejectedValueOnce(new Error("x"));
		await w.vm.load();
		await idle();
		expect(w.vm.catalog).toEqual([{ name: "p1" }]);
	});
});

describe("first load never waits forever", () => {
	it("shows the list after 12 s even if the catalog stalls", async () => {
		setPool([keyModel("openai", "gpt-4o", 0)]);
		api.getModelCatalogUi.mockImplementation(() => new Promise(() => {}));
		vi.useFakeTimers();
		const w = mount(LlmPoolEditor, { props: { editable: true } });
		await vi.advanceTimersByTimeAsync(11000);
		expect(w.vm.loaded).toBe(false);

		await vi.advanceTimersByTimeAsync(2000);
		expect(w.vm.loaded).toBe(true);
		expect(w.vm.rows).toHaveLength(1);
		// The catalog is still on its way, so its own line says so.
		expect(w.text()).toContain("Loading models");
	});

	it("waits for a slow pool fetch and draws its answer when it lands, past 12 s", async () => {
		const cfg = deferred();
		api.getLlmConfig.mockImplementation(() => cfg.promise);
		vi.useFakeTimers();
		const w = mount(LlmPoolEditor, { props: { editable: true } });
		await vi.advanceTimersByTimeAsync(13000);
		// Never an empty pool someone could save over: the pool read is not capped.
		expect(w.vm.loaded).toBe(false);
		expect(w.find(".jv-flist-empty").exists()).toBe(false);

		cfg.resolve({ ...clone(serverPool), models: [keyModel("openai", "gpt-4o", 0)] });
		await vi.advanceTimersByTimeAsync(50);
		expect(w.vm.loaded).toBe(true);
		expect(w.vm.rows).toHaveLength(1);
	});

	it("shows only Retry when the pool fetch fails, never an empty pool with Add", async () => {
		api.getLlmConfig.mockRejectedValueOnce(new Error("network"));
		const w = await mountEditor({ editable: true });

		expect(w.vm.loaded).toBe(true);
		expect(w.text()).toContain("Retry");
		expect(w.find(".jv-flist-empty").exists()).toBe(false);
		expect(w.find(".jv-flist-addbtn").exists()).toBe(false);
	});

	it("still applies a sync status that lands after 12 s, and polls a pending one", async () => {
		setPool([keyModel("openai", "gpt-4o", 0)]);
		const late = deferred();
		api.getLlmSyncStatus.mockImplementationOnce(() => late.promise);
		vi.useFakeTimers();
		const w = mount(LlmPoolEditor, { props: { editable: true } });
		await vi.advanceTimersByTimeAsync(13000);
		expect(w.vm.loaded).toBe(true);

		expect(api.getLlmSyncStatus).toHaveBeenCalledTimes(1);

		late.resolve({
			...clone(syncStatus),
			last_sync_status: "pending: provisioning",
			pending: true,
		});
		// The late "pending" answer starts the poller, whose first poll asks again.
		await vi.advanceTimersByTimeAsync(3000);
		expect(api.getLlmSyncStatus.mock.calls.length).toBeGreaterThan(1);
	});
});

/**
 * #809: the edit panel's action footer is ONE row in every state. While the
 * paste-back sign-in spine is up it owns the only action row (Cancel + Connect);
 * the panel footer's Close used to render on a second row under it.
 */
describe("edit panel footer layout (#809)", () => {
	const claude = (order = 1) =>
		subModel("claude-opus-5", order, [
			{ upstream: "anthropic", account_ref: "CLAUDE_stored", label: "Claude subscription" },
		]);
	const codex = () => subModel("gpt-5.6-terra", 0, [account("SUB_stored", "test@example.com")]);

	// Every action button inside the open panel, grouped by the row container it
	// sits in, so "one row" is asserted structurally and not by pixel position.
	function actionRows(w) {
		const panel = w.find(".jv-cfgpanel");
		const rows = panel.findAll(".jv-cn-acts, .jv-cfgpanel-acts");
		return rows.map((r) => r.findAll("button").map((b) => b.text()));
	}

	it("Chat subscription sign-in: Cancel and Connect share one row, no lone Close", async () => {
		setPool([codex(), claude()]);
		const w = await mountEditor();
		w.vm.quickReconnect(1);
		await idle();

		expect(w.text()).toContain("Edit model");
		expect(actionRows(w)).toEqual([["Cancel", "Connect"]]);
		expect(w.find(".jv-cfgpanel-acts").exists()).toBe(false);
	});

	it("Cancel steps back to the account list, where Close is the footer's only button", async () => {
		setPool([codex(), claude()]);
		const w = await mountEditor();
		w.vm.quickReconnect(1);
		await idle();

		const cancel = w.find(".jv-cn-acts").findAll("button")[0];
		await cancel.trigger("click");
		await idle();

		expect(w.vm.panel.open).toBe(true);
		const footer = w.find(".jv-cfgpanel-acts");
		expect(footer.findAll("button").map((b) => b.text())).toContain("Close");
		expect(w.find(".jv-cn-acts").exists()).toBe(false);
	});

	it("Connect stays disabled until a code is pasted", async () => {
		setPool([codex(), claude()]);
		const w = await mountEditor();
		w.vm.quickReconnect(1);
		await idle();

		const connect = w
			.find(".jv-cn-acts")
			.findAll("button")
			.find((b) => b.text() === "Connect");
		expect(connect.attributes("disabled")).toBeDefined();
	});

	it("API key tab keeps a single footer row: Close + Save and apply", async () => {
		setPool([keyModel("openai", "gpt-4o", 0)]);
		const w = await mountEditor();
		w.vm.openEdit(0);
		await idle();

		expect(actionRows(w)).toEqual([["Close", "Save and apply"]]);
		// Same button size across the row (Close used to be a small button next to a
		// regular-size primary, so the two never lined up on the bottom edge).
		const footer = w.find(".jv-cfgpanel-acts");
		for (const b of footer.findAll("button")) expect(b.classes()).not.toContain("jv-btn--sm");
	});

	it("Chat subscription with a connected account keeps Close + Save and apply", async () => {
		setPool([codex()]);
		const w = await mountEditor();
		w.vm.openEdit(0);
		await idle();

		expect(actionRows(w)).toEqual([["Close", "Save and apply"]]);
	});

	// The device-code flow (Kimi) has a spine Cancel but no Connect to pair it with,
	// so the footer's Close/Cancel must keep rendering. Widening spineCancelPaired
	// to cover it would leave the panel with no way to close itself.
	it.each([
		["edit", "Close"],
		["add", "Cancel"],
	])("device-code flow in %s mode keeps the footer %s", async (mode, label) => {
		if (mode === "edit") {
			setPool([codex(), claude()]);
			const w = await mountEditor();
			w.vm.quickReconnect(1);
			await idle();
			w.vm.panelRow._connect.deviceFlow = true;
			await idle();
			expect(w.vm.panel.mode).toBe("edit");
			expect(w.vm.spineCancelPaired).toBe(false);
			const footer = w.find(".jv-cfgpanel-acts");
			expect(footer.exists()).toBe(true);
			expect(footer.findAll("button").map((b) => b.text())).toContain(label);
		} else {
			setPool([]);
			const w = await mountEditor();
			w.vm.openAdd();
			await idle();
			w.vm.panelRow._connect.deviceFlow = true;
			await idle();
			expect(w.vm.panel.mode).toBe("add");
			expect(w.vm.spineCancelPaired).toBe(false);
			const footer = w.find(".jv-cfgpanel-acts");
			expect(footer.exists()).toBe(true);
			expect(footer.findAll("button").map((b) => b.text())).toContain(label);
		}
	});

	it("add mode still pairs Connect + Cancel on one row with no second footer", async () => {
		setPool([]);
		const w = await mountEditor();
		w.vm.openAdd();
		await idle();

		expect(actionRows(w)).toEqual([["Connect", "Cancel"]]);
	});
});

describe("reordering the accounts of one subscription row (live finding 2026-11-23)", () => {
	const accounts = () => [account("SUB_a", "a@x.com"), account("SUB_b", "b@x.com")];
	const refs = (models) => models[0].subscription.accounts.map((a) => a.account_ref);

	it("saves the swapped order and shows it again after the reload", async () => {
		setPool([subModel("gpt-5", 0, accounts())]);
		const w = await mountEditor();
		w.vm.moveAccount(w.vm.rows[0], 1, -1);
		await w.vm.applyOrder();
		await idle();
		expect(refs(savedModels())).toEqual(["SUB_b", "SUB_a"]);
		expect(w.vm.rows[0].accounts.map((a) => a.account_ref)).toEqual(["SUB_b", "SUB_a"]);
		expect(w.vm.orderDirty).toBe(false);
	});

	it("keeps the unapplied banner while the apply is still pending, then clears it", async () => {
		setPool([subModel("gpt-5", 0, accounts())]);
		syncStatus = {
			...syncStatus,
			last_sync_status: "pending: admin applying config",
			pending: true,
		};
		const w = await mountEditor();
		w.vm.moveAccount(w.vm.rows[0], 1, -1);
		const applying = w.vm.applyOrder();
		await idle();
		expect(w.vm.orderDirty).toBe(true); // the apply has not settled: the banner is honest
		syncStatus = { ...syncStatus, last_sync_status: "ok (pool via admin)", pending: false };
		await applying;
		expect(w.vm.orderDirty).toBe(false);
	});
});

describe("one idempotency key per Apply attempt", () => {
	const twoAccounts = () =>
		setPool([
			subModel("gpt-5", 0, [account("SUB_a", "a@x.com"), account("SUB_b", "b@x.com")]),
			keyModel("openai", "gpt-4o", 1),
		]);
	const keyOfCall = (n) => api.saveLlmPool.mock.calls[n][3];

	it("sends a key with every Apply", async () => {
		twoAccounts();
		const w = await mountEditor();

		await w.vm.removeAccount(w.vm.rows[0], 1);
		await idle();

		expect(keyOfCall(0)).toMatch(/^apply-/);
	});

	it("reuses the key when the answer was lost and the same Apply is retried", async () => {
		twoAccounts();
		api.saveLlmPool.mockRejectedValue(new Error("Failed to fetch"));
		const w = await mountEditor();

		await w.vm.removeAccount(w.vm.rows[0], 1);
		await idle();
		await w.vm.removeAccount(w.vm.rows[0], 1);
		await idle();

		expect(api.saveLlmPool).toHaveBeenCalledTimes(2);
		expect(keyOfCall(1)).toBe(keyOfCall(0));
	});

	it("mints a new key after the server answered with an error", async () => {
		twoAccounts();
		api.saveLlmPool.mockRejectedValue(
			Object.assign(new Error("rejected"), { status: 417, messages: ["Could not apply."] })
		);
		const w = await mountEditor();

		await w.vm.removeAccount(w.vm.rows[0], 1);
		await idle();
		await w.vm.removeAccount(w.vm.rows[0], 1);
		await idle();

		expect(api.saveLlmPool).toHaveBeenCalledTimes(2);
		expect(keyOfCall(1)).not.toBe(keyOfCall(0));
	});

	it("mints a new key after a successful Apply", async () => {
		twoAccounts();
		const w = await mountEditor();

		await w.vm.removeAccount(w.vm.rows[0], 1);
		await idle();
		twoAccounts();
		await w.vm.load?.();
		await w.vm.removeAccount(w.vm.rows[0], 1);
		await idle();

		expect(api.saveLlmPool.mock.calls.length).toBeGreaterThanOrEqual(2);
		expect(keyOfCall(1)).not.toBe(keyOfCall(0));
	});
});
