import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { mount } from "@vue/test-utils";
import { reactive } from "vue";

const store = reactive({ mobile: false });
vi.mock("@/stores/shell", () => ({ useShellStore: () => store }));
vi.mock("frappe-ui", () => ({
	Button: { props: ["label"], template: "<button>{{ label }}</button>" },
}));
vi.mock("@/data/session", () => ({ session: { user: "u@example.com" } }));
vi.mock("@/lib/errorReporter", () => ({ report: vi.fn() }));
vi.mock("@/api/notices", () => ({ listNotices: vi.fn(), markNoticesRead: vi.fn() }));
vi.mock("@/branding", () => ({ brand: { agentName: "Jarvis" } }));
vi.mock("@/components/JarvisMark.vue", () => ({ default: { template: "<i />" } }));

const { default: NotifyToaster } = await import("./NotifyToaster.vue");
const { pushToast, dismissToast, useToasts } = await import("./globalNotifier");

let w;
const mountToaster = () =>
	(w = mount(NotifyToaster, {
		global: { stubs: { TransitionGroup: false } },
	}));
const opener = () => w.find("[data-testid=toast-open]");
const card = () => opener().element.parentElement;
const review = () => w.findAll("button").find((b) => b.text() === "Review");

beforeEach(() => {
	vi.useFakeTimers();
	store.mobile = false;
});
afterEach(() => {
	for (const t of [...useToasts().value]) dismissToast(t.id);
	w.unmount();
	vi.useRealTimers();
});

describe("NotifyToaster", () => {
	it("sits at the top on desktop and opens the item once from Review", async () => {
		const onClick = vi.fn();
		pushToast({ title: "Waiting", body: "New supplier", onClick, waiting: true });
		mountToaster();
		expect(w.classes()).toContain("top-[60px]");
		expect(w.find("[data-testid=toast-waiting]").exists()).toBe(true);
		await review().trigger("click");
		expect(onClick).toHaveBeenCalledTimes(1);
		expect(useToasts().value).toHaveLength(0);
	});

	it("waits while the pointer is on it", async () => {
		pushToast({ title: "Waiting", waiting: true });
		mountToaster();
		card().dispatchEvent(new Event("mouseenter"));
		vi.advanceTimersByTime(60000);
		expect(useToasts().value).toHaveLength(1);
		card().dispatchEvent(new Event("mouseleave"));
		vi.advanceTimersByTime(12000);
		expect(useToasts().value).toHaveLength(0);
	});

	it.each([false, true])("opens from a real button (phone width: %s)", async (mobile) => {
		store.mobile = mobile;
		const onClick = vi.fn();
		pushToast({ title: "Waiting", body: "New supplier", onClick, waiting: true });
		mountToaster();
		expect(opener().element.tagName).toBe("BUTTON");
		expect(opener().text()).toContain("New supplier");
		await opener().trigger("click");
		expect(onClick).toHaveBeenCalledTimes(1);
		expect(useToasts().value).toHaveLength(0);
	});

	it("is announced once, by the stack alone", () => {
		pushToast({ title: "Waiting", waiting: true });
		mountToaster();
		expect(w.attributes("aria-live")).toBe("polite");
		expect(w.findAll("[role=status], [role=alert], [aria-live]")).toHaveLength(1);
	});

	it("dismisses without opening", async () => {
		const onClick = vi.fn();
		pushToast({ title: "Waiting", onClick, waiting: true });
		mountToaster();
		await w.get('[aria-label="Dismiss"]').trigger("click");
		expect(onClick).not.toHaveBeenCalled();
		expect(useToasts().value).toHaveLength(0);
	});

	it("leaves other messages plain", () => {
		pushToast({ title: "Chat A", body: "Reply ready" });
		mountToaster();
		expect(review()).toBeUndefined();
		expect(w.find("[data-testid=toast-waiting]").exists()).toBe(false);
	});

	it("is unchanged at phone width", () => {
		store.mobile = true;
		pushToast({ title: "Waiting", waiting: true });
		mountToaster();
		expect(w.classes()).toContain("bottom-5");
		expect(w.classes()).not.toContain("top-[60px]");
		expect(review()).toBeUndefined();
	});
});
