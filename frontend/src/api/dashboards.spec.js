import { beforeEach, describe, expect, it, vi } from "vitest";

const call = vi.hoisted(() => vi.fn());
vi.mock("frappe-ui", () => ({ call }));

import { resolveFilterDefaults } from "./dashboards";

beforeEach(() => call.mockReset());

describe("resolveFilterDefaults", () => {
	it("posts the defs as a JSON string and unwraps the {ok, data} envelope", async () => {
		call.mockResolvedValue({ ok: true, data: { company: { status: "ok", value: "ACME" } } });
		const defs = [{ fieldname: "company", default: "$user_default" }];

		const out = await resolveFilterDefaults(defs);

		expect(call).toHaveBeenCalledWith("jarvis.chat.dashboards_api.resolve_filter_defaults", {
			filter_defs: JSON.stringify(defs),
		});
		expect(out).toEqual({ company: { status: "ok", value: "ACME" } });
	});

	it("passes an error envelope through so the caller can treat it as failed", async () => {
		const env = { ok: false, error: { code: "InvalidArgumentError", message: "bad" } };
		call.mockResolvedValue(env);
		expect(await resolveFilterDefaults([])).toEqual(env);
	});
});
