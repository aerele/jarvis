import { beforeEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount } from "@vue/test-utils";

vi.mock(
	"frappe-ui",
	async () => (await import("@/pages/agents/components/frappeUiStubs.js")).stubs,
);
vi.mock("@/api/agentsFramework", () => ({ connectCard: vi.fn() }));
vi.mock("@/components/settings/oauthSignin", () => ({ signIn: vi.fn() }));
const openSettings = vi.fn();
vi.mock("@/stores/shell", () => ({ useShellStore: () => ({ openSettings }) }));

import { connectCard } from "@/api/agentsFramework";
import { signIn } from "@/components/settings/oauthSignin";
import ConnectCard from "./ConnectCard.vue";

const mountCard = async (answer) => {
	connectCard.mockResolvedValue(answer);
	const w = mount(ConnectCard, { props: { app: "gmail" } });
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
});
