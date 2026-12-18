import { describe, it, expect, vi } from "vitest";

const api = vi.hoisted(() => ({ listAgents: vi.fn(), getAgentLimits: vi.fn() }));
vi.mock("@/api/agentsFramework", () => api);
vi.mock("@/lib/agentUnread", () => ({ publishAgents: vi.fn() }));
vi.mock("@/lib/agentRefresh", () => ({ useAgentRefresh: vi.fn() }));

import { useAgentRoster } from "./useAgentRoster";

describe("useAgentRoster remove", () => {
	it("drops a deleted agent at once and keeps it out when a list read that was already on its way ends", async () => {
		const a = { name: "UA-1" };
		const b = { name: "UA-2" };
		api.getAgentLimits.mockResolvedValue({ owned: 1 });
		api.listAgents.mockResolvedValue([a, b]);
		const strip = useAgentRoster();
		await strip.load();
		const settings = useAgentRoster(); // another screen's roster, same tab
		await settings.load();
		let finish;
		api.listAgents.mockReturnValue(new Promise((r) => (finish = r)));
		const late = strip.refresh(); // started while the delete was still running
		await settings.remove("UA-1");
		finish([a, b]); // the stale answer still lists the deleted agent
		await late;
		expect(strip.agents.value.map((x) => x.name)).toEqual(["UA-2"]);
		strip.upsert(a);
		expect(strip.agents.value.map((x) => x.name)).toEqual(["UA-2"]);
	});
});
