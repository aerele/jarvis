import { describe, it, expect, vi } from "vitest";
import { shallowMount } from "@vue/test-utils";

const SITE_ZONE = "Pacific/Kiritimati"; // UTC+14: no viewer's clock agrees with it by chance

vi.mock("frappe-ui", async () => {
	const dayjs = (await vi.importActual("dayjs")).default;
	dayjs.extend((await vi.importActual("dayjs/plugin/utc")).default);
	dayjs.extend((await vi.importActual("dayjs/plugin/timezone")).default);
	// What frappe-ui's own does once AppShell has told it the site's timezone.
	return { dayjs, dayjsLocal: (d) => dayjs.tz(d, SITE_ZONE), getConfig: () => null };
});
vi.mock("@/charts/EChart.vue", () => ({ default: { template: "<div />" } }));
vi.mock("@/charts/usageCharts.js", () => ({ usageTrendBarOption: () => ({}) }));

import UsageReport from "./UsageReport.vue";

const totals = { displayedTokens: 10, turns: 1 };
const lastUsage = (updatedAt) =>
	shallowMount(UsageReport, {
		props: { result: { totals, daily: [], providerDaily: [], models: [], updatedAt } },
	})
		.text()
		.match(/Last usage (.*?)(?=\s{2,}|$)/)?.[1];

describe("Last usage", () => {
	it("reads the server's time as the site's and shows it on the viewer's clock", () => {
		const shown = new Intl.DateTimeFormat(undefined, {
			month: "short",
			day: "numeric",
			hour: "numeric",
			minute: "2-digit",
		}).format(Date.UTC(2026, 11, 17, 2, 16));
		expect(lastUsage("2026-12-17T16:16:45")).toContain(shown);
		expect(lastUsage("2026-12-17T16:16:45.123456")).toContain(shown);
	});

	it.each([[null], ["not a date"]])("%s is unavailable", (value) => {
		expect(lastUsage(value)).toContain("unavailable");
	});
});
