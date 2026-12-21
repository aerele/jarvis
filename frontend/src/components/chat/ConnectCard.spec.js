import { beforeEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount } from "@vue/test-utils";

vi.mock(
	"frappe-ui",
	async () => (await import("@/pages/agents/components/frappeUiStubs.js")).stubs
);
vi.mock("@/api/agentsFramework", () => ({ connectCard: vi.fn(), addAgentApp: vi.fn() }));
vi.mock("@/components/settings/oauthSignin", () => ({ signIn: vi.fn() }));
const openSettings = vi.fn();
vi.mock("@/stores/shell", () => ({ useShellStore: () => ({ openSettings }) }));

import { addAgentApp, connectCard } from "@/api/agentsFramework";
import { signIn } from "@/components/settings/oauthSignin";
import ConnectCard from "./ConnectCard.vue";

const mountCard = async (answer, agent = "") => {
	connectCard.mockResolvedValue(answer);
	const w = mount(ConnectCard, { props: { app: "gmail", agent } });
	await flushPromises();
	return w;
};

describe("ConnectCard", () => {
	beforeEach(() => vi.clearAllMocks());

	it("the button starts the sign-in on the connector row, then says connected", async () => {
		signIn.mockResolvedValue({ status: "connected" });
		const w = await mountCard({
			app: "gmail",
			label: "Gmail",
			connector: "CONN-1",
			connected: false,
		});
		expect(w.text()).toContain("Connect Gmail");
		await w.find("button").trigger("click");
		await flushPromises();
		expect(signIn).toHaveBeenCalledWith("CONN-1", { label: "Gmail" });
		expect(w.text()).toContain("Gmail is connected");
		expect(w.find("button").exists()).toBe(false);
	});

	it("a connected app shows no button", async () => {
		const w = await mountCard({
			app: "gmail",
			label: "Gmail",
			connector: "CONN-1",
			connected: true,
		});
		expect(w.text()).toContain("Gmail is connected");
		expect(w.find("button").exists()).toBe(false);
	});

	it("an unknown app renders nothing", async () => {
		const w = await mountCard({
			app: "gmail",
			label: "Gmail",
			connector: "",
			connected: false,
		});
		expect(w.html()).toBe("<!--v-if-->");
	});

	it("an app she has not added yet opens that app's own add dialog, not Browse", async () => {
		const w = await mountCard({
			app: "gmail",
			label: "Gmail",
			preset: "Gmail",
			connector: "",
			connected: false,
			browse: true,
		});
		expect(w.text()).toContain("Connect Gmail");
		await w.find("button").trigger("click");
		expect(openSettings).toHaveBeenCalledWith("connectors", { browse: true, open: "Gmail" });
		expect(signIn).not.toHaveBeenCalled();
		expect(w.find('[aria-label="Gmail logo"]').exists()).toBe(true);
	});

	it("in an agent chat a finished sign-in turns the app on for that agent and tells the panel", async () => {
		signIn.mockResolvedValue({ status: "connected" });
		addAgentApp.mockResolvedValue({ granted: true, agent: { name: "AG-1", apps: [] } });
		const seen = vi.fn();
		window.addEventListener("jarvis:agent-apps", seen);
		const w = await mountCard(
			{ app: "gmail", label: "Gmail", connector: "CONN-1", connected: false },
			"AG-1"
		);
		await w.find("button").trigger("click");
		await flushPromises();
		window.removeEventListener("jarvis:agent-apps", seen);
		expect(addAgentApp).toHaveBeenCalledWith("AG-1", "gmail");
		expect(seen).toHaveBeenCalledTimes(1);
	});

	it("in the main chat nothing is turned on for any agent", async () => {
		signIn.mockResolvedValue({ status: "connected" });
		const w = await mountCard({
			app: "gmail",
			label: "Gmail",
			connector: "CONN-1",
			connected: false,
		});
		await w.find("button").trigger("click");
		await flushPromises();
		expect(addAgentApp).not.toHaveBeenCalled();
	});

	it("an app added on the Connectors page flips the card by itself, then grants it", async () => {
		vi.useFakeTimers();
		try {
			addAgentApp.mockResolvedValue({ granted: true, agent: { name: "AG-1" } });
			const w = await mountCard(
				{ app: "gmail", label: "Gmail", connector: "", connected: false, browse: true },
				"AG-1"
			);
			await w.find("button").trigger("click");
			expect(openSettings).toHaveBeenCalled();
			connectCard.mockResolvedValue({
				app: "gmail",
				label: "Gmail",
				connector: "C",
				connected: true,
			});
			await vi.advanceTimersByTimeAsync(3100);
			await flushPromises();
			expect(w.text()).toContain("Gmail is connected");
			expect(w.find("button").exists()).toBe(false);
			expect(addAgentApp).toHaveBeenCalledWith("AG-1", "gmail");
		} finally {
			vi.useRealTimers();
		}
	});
});
