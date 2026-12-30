import { beforeEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount } from "@vue/test-utils";

const api = vi.hoisted(() => ({ listNotices: vi.fn(), markNoticesRead: vi.fn() }));
vi.mock("@/api/notices", () => api);
vi.mock("@/utils/datetime", () => ({ timeAgo: () => "now" }));
vi.mock("@/stores/shell", () => ({ useShellStore: () => ({ mobile: false }) }));
const push = vi.hoisted(() => vi.fn());
vi.mock("vue-router", () => ({ useRouter: () => ({ push }) }));
vi.mock("frappe-ui", async () => {
	const { h, ref } = await import("vue");
	return {
		Badge: { props: ["label"], render: (c) => h("i", { class: "badge" }, c.label) },
		Button: {
			props: ["label"],
			render: (c) => h("button", { "data-label": c.label }, c.label),
		},
		FeatherIcon: { render: () => null },
		Tooltip: { render: (c) => c.$slots.default() },
		Popover: {
			setup(_p, { slots }) {
				const open = ref(false);
				return () =>
					h("div", [
						slots.target({
							isOpen: open.value,
							togglePopover: () => (open.value = !open.value),
						}),
						open.value && slots.body({ close: () => (open.value = false) }),
					]);
			},
		},
	};
});

const row = (n, extra) => ({
	name: "jarvis-appr-" + n,
	title: "Item " + n,
	link: "/jarvis/approvals/" + n,
	read: false,
	created_at: "2026-12-24",
	...extra,
});
const answer = (rows, unread = rows.filter((r) => !r.read).length) =>
	api.listNotices.mockResolvedValue({ rows, unread });

let notices, NoticeBell;
beforeEach(async () => {
	vi.resetModules();
	[api.listNotices, api.markNoticesRead, push].forEach((f) => f.mockReset());
	api.markNoticesRead.mockResolvedValue({ ok: true });
	window.approval_notices_enabled = true;
	notices = await import("./notices");
	NoticeBell = (await import("@/components/shell/NoticeBell.vue")).default;
});

describe("the bell's state", () => {
	it("asks for nothing and shows nothing while the site switch is off", async () => {
		window.approval_notices_enabled = false;
		await notices.loadNotices();
		await notices.onNoticeEvent({ kind: "notice:new" });
		expect(api.listNotices).not.toHaveBeenCalled();
		expect(mount(NoticeBell).find("button").exists()).toBe(false);
	});

	it("drops a closed notice at once, before the server answers", async () => {
		answer([row("a"), row("b")]);
		await notices.loadNotices();
		api.listNotices.mockReturnValue(new Promise(() => {}));
		notices.onNoticeEvent({ kind: "notice:closed", notice: "jarvis-appr-a" });
		const { rows, unread } = notices.useNotices();
		expect(rows.value.map((r) => r.name)).toEqual(["jarvis-appr-b"]);
		expect(unread.value).toBe(1);
	});

	it("re-reads when something changes during a read, and ignores the older answer", async () => {
		let first;
		api.listNotices.mockReturnValueOnce(new Promise((r) => (first = r)));
		answer([row("new")]);
		const done = notices.loadNotices();
		notices.onNoticeEvent({ kind: "notice:new" });
		first({ rows: [row("old")], unread: 1 });
		await done;
		expect(api.listNotices).toHaveBeenCalledTimes(2);
		expect(notices.useNotices().rows.value[0].name).toBe("jarvis-appr-new");
	});

	it("puts the unread mark back when saving the read failed", async () => {
		answer([row("a")]);
		await notices.loadNotices();
		api.markNoticesRead.mockRejectedValue(new Error("offline"));
		await notices.readNotices("jarvis-appr-a");
		expect(notices.useNotices().unread.value).toBe(1);
	});

	it("routes app links inside the app, and opens the board for any other", () => {
		notices.openNoticeLink({ push }, "/jarvis/approvals?held=X");
		expect(push).toHaveBeenCalledWith("/approvals?held=X");
		push.mockClear();
		for (const bad of ["https://evil.test", "//evil.test", "javascript:alert(1)", "", null]) {
			push.mockClear();
			notices.openNoticeLink({ push }, bad);
			expect(push.mock.calls).toEqual([["/approvals"]]);
		}
	});
});

describe("NoticeBell", () => {
	it("shows the count, opens the item and marks it read", async () => {
		answer([row("a", { title: "Tom & <b>Co</b>" }), row("b", { read: true })]);
		await notices.loadNotices();
		const w = mount(NoticeBell);
		expect(w.find(".badge").text()).toBe("1");
		await w.get('[data-testid="notice-bell"]').trigger("click");
		await flushPromises();
		expect(w.text()).toContain("Tom & <b>Co</b>");
		await w.get("li button").trigger("click");
		expect(push).toHaveBeenCalledWith("/approvals/a");
		expect(api.markNoticesRead).toHaveBeenCalledWith("jarvis-appr-a");
		expect(w.find("li").exists()).toBe(false);
	});

	it("caps a long count, marks all read, and says when nothing waits", async () => {
		answer([row("a")], 120);
		await notices.loadNotices();
		const w = mount(NoticeBell);
		expect(w.find(".badge").text()).toBe("99+");
		await w.get('[data-testid="notice-bell"]').trigger("click");
		answer([]);
		await w.get('[data-label="Mark all as read"]').trigger("click");
		await flushPromises();
		expect(api.markNoticesRead).toHaveBeenCalledWith(undefined);
		expect(w.text()).toContain("Nothing is waiting for you.");
	});

	it("fills by itself, without waiting for the live connection", async () => {
		answer([row("a")]);
		const w = mount(NoticeBell);
		await flushPromises();
		expect(w.find(".badge").text()).toBe("1");
	});

	it("says so when the first load failed, and Retry loads the list", async () => {
		api.listNotices.mockRejectedValue(new Error("down"));
		await notices.loadNotices();
		const w = mount(NoticeBell);
		await w.get('[data-testid="notice-bell"]').trigger("click");
		await flushPromises();
		expect(w.get('[role="alert"]').text()).toContain("could not be loaded");
		answer([row("a")]);
		await w.get('[data-label="Retry"]').trigger("click");
		await flushPromises();
		expect(w.find('[role="alert"]').exists()).toBe(false);
		expect(w.text()).toContain("Item a");
	});

	it("never says nothing waits when a later refresh failed", async () => {
		answer([]);
		await notices.loadNotices();
		api.listNotices.mockRejectedValue(new Error("down"));
		const w = mount(NoticeBell);
		await w.get('[data-testid="notice-bell"]').trigger("click");
		await flushPromises();
		expect(w.text()).not.toContain("Nothing is waiting");
		expect(w.find('[data-label="Retry"]').exists()).toBe(true);
	});

	it("keeps the list it has when a refresh failed, and says it may be old", async () => {
		answer([row("a")]);
		await notices.loadNotices();
		api.listNotices.mockRejectedValue(new Error("down"));
		const w = mount(NoticeBell);
		await w.get('[data-testid="notice-bell"]').trigger("click");
		await flushPromises();
		expect(w.text()).toContain("Item a");
		expect(w.get('[role="alert"]').text()).toContain("may be out of date");
	});
});
