import { describe, expect, it } from "vitest";
import {
	connectorFailedTitle,
	connectorRowLabel,
	humanizeAction,
	parsePendingConnectorSummary,
} from "./connectorActionLabels.js";

describe("connector row labels", () => {
	it("words a known action from its args, past and present", () => {
		const row = {
			connector: "github",
			action: "create_pull_request",
			args: { owner: "aerele", repo: "jarvis", title: "x" },
		};
		expect(connectorRowLabel(row)).toBe("GitHub: Opened a pull request in aerele/jarvis");
		expect(connectorRowLabel(row, { tense: "present" })).toBe("GitHub: Open a pull request in aerele/jarvis");
		expect(
			connectorRowLabel({ connector: "github", action: "push_files", args: { branch: "fix/a", files: [{}, {}] } })
		).toBe("GitHub: Pushed 2 files to fix/a");
		expect(
			connectorRowLabel({ connector: "github", action: "merge_pull_request", args: { pullNumber: 7 } })
		).toBe("GitHub: Merged #7");
	});

	it("humanizes an action it does not know and uses the loaded label", () => {
		expect(humanizeAction("list_tags")).toBe("List tags");
		expect(connectorRowLabel({ connector: "github", action: "list_tags" })).toBe("GitHub: List tags");
		expect(
			connectorRowLabel({ connector: "x1", action: "send_mail" }, { known: { label: "Acme Mail" } })
		).toBe("Acme Mail: Send mail");
	});

	it("reads the connector and action out of a parked call's backend summary", () => {
		expect(parsePendingConnectorSummary("call_connector connector=github action=create_issue")).toEqual({
			connector: "github",
			action: "create_issue",
		});
		expect(parsePendingConnectorSummary("create_doc doctype=Task")).toBeNull();
	});
});

describe("connectorFailedTitle", () => {
	it("reads as a plain failure, not a past-tense success", () => {
		const t = connectorFailedTitle(
			{ connector: "github", action: "create_pull_request", args: { owner: "aerele", repo: "jarvis" } },
			{ known: { label: "GitHub" } }
		);
		expect(t).toMatch(/^GitHub could not open a pull request/);
		expect(t).not.toMatch(/Opened|didn't run/);
	});
});
