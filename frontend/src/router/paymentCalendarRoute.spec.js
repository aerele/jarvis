import { afterEach, beforeEach, expect, it, vi } from "vitest";

vi.mock("vue-router", async (importOriginal) => {
	const router = await importOriginal();
	return { ...router, createWebHistory: router.createMemoryHistory };
});
vi.mock("@/views/ChatView.vue", () => ({ default: { name: "ChatView" } }));
vi.mock("@/onboarding/readiness.js", () => ({ isWorkspaceReady: async () => true }));
vi.mock("@/pages/dashboards/DashboardsPage.vue", () => ({ default: { name: "DashboardsPage" } }));
vi.mock("@/pages/payment-calendar/PaymentCalendarPage.vue", () => ({
	default: { name: "PaymentCalendarPage" },
}));
vi.mock("@/pages/payment-calendar-v2/PaymentCalendarV2Page.vue", () => ({
	default: { name: "PaymentCalendarV2Page" },
}));

import PaymentCalendarV2Page from "@/pages/payment-calendar-v2/PaymentCalendarV2Page.vue";
import router from "./index.js";

const PATH = "/dashboards/payment-calendar";

beforeEach(async () => {
	vi.stubGlobal("can_view_payment_calendar", true);
	await router.push("/");
});

afterEach(() => vi.unstubAllGlobals());

it("old path loads the v2 page", async () => {
	await router.push(PATH);
	const route = router.currentRoute.value;
	expect(route.name).toBe("PaymentCalendar");
	expect(route.matched[0].components.default).toBe(PaymentCalendarV2Page);
});

it("v2 path redirects and keeps the basis query", async () => {
	await router.push(`${PATH}-v2?basis=posting&ym=2026-11#calendar`);
	expect(router.currentRoute.value).toMatchObject({
		path: PATH,
		query: { basis: "posting", ym: "2026-11" },
		hash: "#calendar",
	});
});

it("v1 date query opens that month and selects the day", async () => {
	await router.push(`${PATH}?date=2024-02-29&basis=posting#calendar`);
	expect(router.currentRoute.value.query).toEqual({
		ym: "2024-02",
		day: "2024-02-29",
		basis: "posting",
	});
	expect(router.currentRoute.value.hash).toBe("#calendar");

	await router.push(`${PATH}?date=2026-01-01`);
	expect(router.currentRoute.value.query).toEqual({ ym: "2026-01", day: "2026-01-01" });
});

it.each(["date=2026-05-01&date=2026-05-02", "date="])("drops %s", async (query) => {
	await router.push(`${PATH}?${query}`);
	expect(router.currentRoute.value.query).toEqual({});
});

it("maps a valid legacy date when ym is malformed", async () => {
	await router.push(`${PATH}?ym=2026-13&date=2026-05-04`);
	expect(router.currentRoute.value.query).toEqual({ ym: "2026-05", day: "2026-05-04" });
});

it("drops invalid v1 dates and keeps an explicit v2 month", async () => {
	await router.push(`${PATH}?date=2026-02-29&basis=posting`);
	expect(router.currentRoute.value.query).toEqual({ basis: "posting" });

	await router.push(`${PATH}-v2?date=2026-04-31&ym=2026-05`);
	expect(router.currentRoute.value.query).toEqual({ ym: "2026-05" });

	await router.push(`${PATH}?date=2026-06-01&ym=2026-07`);
	expect(router.currentRoute.value.query).toEqual({ ym: "2026-07", day: "2026-06-01" });
});

it("guard blocks when can_view_payment_calendar is false", async () => {
	vi.stubGlobal("can_view_payment_calendar", false);
	await router.push(PATH);
	expect(router.currentRoute.value.fullPath).toBe("/dashboards?denied=payment-calendar#saved");

	await router.push("/");
	await router.push(`${PATH}-v2?basis=posting`);
	expect(router.currentRoute.value.fullPath).toBe("/dashboards?denied=payment-calendar#saved");
});
