import { describe, expect, it } from "vitest";
import { connectorFailureCopy } from "./connectorFailure.js";

const row = (error, outer = false) => ({
	tool_name: "call_connector",
	tool_result: JSON.stringify(
		outer ? { ok: false, error } : { ok: true, data: { ok: false, error } }
	),
});
const copy = (error, args = { connector: "github" }, known = null) =>
	connectorFailureCopy(row(error), args, known).message;

describe("connectorFailureCopy", () => {
	it("gives one plain line per bench code, with the next step", () => {
		expect(copy({ code: "connector_not_ready" })).toBe(
			"GitHub is not connected. Connect it in Add-ons, then ask again."
		);
		expect(copy({ code: "at_capacity" })).toBe("GitHub is busy. Try again in a minute.");
		expect(copy({ code: "circuit_open" })).toBe("GitHub is busy. Try again in a minute.");
		expect(copy({ code: "transport_error" })).toBe("Could not reach GitHub.");
		expect(copy({ code: "invalid_arguments", message: "owner: required" })).toBe(
			"The request was missing details."
		);
	});

	it("reads the HTTP status the bench put in the message", () => {
		const http = (n) => ({
			code: "http_error",
			message: `The connector refused it (HTTP ${n}). Bad credentials`,
		});
		expect(copy(http(403))).toBe("GitHub said no access. Check the app's permissions.");
		expect(copy(http(401))).toBe("GitHub said no access. Check the app's permissions.");
		expect(copy(http(404))).toBe("GitHub could not find that. Check the repo and name.");
		expect(copy(http(422))).toContain("GitHub said: The connector refused it (HTTP 422)");
	});

	it("shows the app's own words, trimmed to 140 characters, and names the connector by its label", () => {
		const long = `Validation failed: ${"head sha is missing ".repeat(20)}`;
		const line = copy(
			{ code: "tool_error", message: long },
			{ connector: "x1" },
			{ label: "Acme" }
		);
		expect(line.startsWith("Acme said: Validation failed")).toBe(true);
		expect(line.length).toBeLessThanOrEqual("Acme said: ".length + 140);
		expect(line.endsWith("\u2026")).toBe(true);
	});

	it("finds an error on the outside of the result too, and leaves other tools alone", () => {
		expect(
			connectorFailureCopy(row({ code: "transport_error" }, true), { connector: "github" })
				.message
		).toBe("Could not reach GitHub.");
		expect(connectorFailureCopy({ tool_name: "get_list", tool_result: "{}" }, {})).toBeNull();
	});
});
