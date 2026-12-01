import { afterEach, describe, expect, it, vi } from "vitest";
import { nextTick } from "vue";
import {
	mountGrid,
	novemberSnapshot,
	useFakeResizeObserver,
} from "../../../tests/payment-calendar/gridHarness";

// The phone month view (container 540 px or less): one compact cell button per date, the
// selected-day line, the unit caption and the key. Layout is mocked: jsdom has no CSS.
describe("Payment Calendar phone month grid", () => {
	let wrapper;
	useFakeResizeObserver();
	afterEach(() => wrapper?.unmount());
	const phone = (props = {}, width = 360) => {
		wrapper = mountGrid({ width, props: { mode: "month", ...props } });
		return wrapper;
	};
	const cell = (date) => wrapper.get(`[data-cell-date="${date}"]`);
	const trigger = (date) => wrapper.get(`[data-date="${date}"]`);
	const line = () => wrapper.get(".day-summary");

	describe("cell (AC-3)", () => {
		it("holds the date, the status shape and the net inside the one date button", () => {
			phone();
			const button = trigger("2026-11-11");
			expect(button.get(".date-number").text()).toBe("11");
			expect(button.get(".mark").classes()).toContain("partial");
			expect(button.get(".net-short .value").text()).toBe("+44.2k");
			expect(button.get(".net-short .cap").text()).toBe("▲");
			expect(button.get(".net-short").classes()).toContain("positive");
		});
		it("hides marker, figure and star from the accessibility tree", () => {
			phone();
			const button = trigger("2026-11-19");
			expect(button.get(".mark").attributes("aria-hidden")).toBe("true");
			expect(button.get(".net-short").attributes("aria-hidden")).toBe("true");
			expect(button.get(".hotspot").attributes("aria-hidden")).toBe("true");
		});
		it("names the phone button with the status, the exact net and the visible figure", () => {
			phone();
			const name = trigger("2026-11-11").attributes("aria-label");
			expect(name).toBe(
				"Wednesday, 11 Nov, supplier status partial, payable \u20B942,048.00, receivable \u20B986,250.00, net +\u20B944,202.00 (+44.2k)"
			);
			expect(name).toContain(trigger("2026-11-11").get(".net-short .value").text());
		});
		it("keeps develop's button name on a desktop grid", () => {
			wrapper = mountGrid({ width: 1200, props: { mode: "month" } });
			expect(trigger("2026-11-11").attributes("aria-label")).toBe(
				"Wednesday, 11 Nov, payable \u20B942,048.00, receivable \u20B986,250.00"
			);
		});
		it("uses a different marker shape class for each status", () => {
			phone();
			expect(trigger("2026-11-06").get(".mark").classes()).toContain("settled");
			expect(trigger("2026-11-04").get(".mark").classes()).toContain("partial");
			expect(trigger("2026-11-12").get(".mark").classes()).toContain("unpaid");
		});
		it("shows no marker for No dues and a dash for a date with no amounts", () => {
			phone();
			expect(trigger("2026-11-25").find(".mark").exists()).toBe(false);
			expect(trigger("2026-11-25").get(".net-short .value").text()).toBe("—");
		});
		it("shows n/a for activity with a null net", () => {
			const snapshot = novemberSnapshot();
			snapshot.projection.days["2026-11-11"].net = null;
			phone({ snapshot });
			expect(trigger("2026-11-11").get(".net-short .value").text()).toBe("n/a");
		});
		it("shows a rounded-zero net as 0 with the neutral class", () => {
			const snapshot = novemberSnapshot();
			snapshot.projection.days["2026-11-12"].net = "-0.40";
			phone({ snapshot });
			expect(trigger("2026-11-12").get(".net-short .value").text()).toBe("0");
			expect(trigger("2026-11-12").get(".net-short").classes()).toContain("zero");
		});
		it("shows only the date for a date that cannot be selected", () => {
			const snapshot = novemberSnapshot();
			snapshot.scope.selectable_end = "2026-11-30";
			phone({ snapshot });
			expect(trigger("2026-12-02").attributes("disabled")).toBeDefined();
			expect(trigger("2026-12-02").find(".net-short").exists()).toBe(false);
			expect(trigger("2026-12-02").find(".mark").exists()).toBe(false);
		});
	});

	describe("selected-day line (AC-4)", () => {
		it("shows the exact Pay and Receive amounts and the signed net for the selected date", () => {
			phone();
			expect(line().get(".day-summary-heading").text()).toBe(
				"Wed, 11 Nov · Supplier status partial"
			);
			const buttons = line().findAll("button");
			expect(buttons.map((b) => b.attributes("aria-label"))).toEqual([
				"Pay: view payable invoices for 11 Nov, ₹42,048.00",
				"Receive: view receivable invoices for 11 Nov, ₹86,250.00",
			]);
			expect(buttons.map((b) => b.text())).toEqual(["Pay₹42,048.00", "Receive₹86,250.00"]);
			expect(line().text()).toContain("Net +₹44,202.00");
		});
		it("sits after the grid, outside role=grid, with no live region and no data-date", () => {
			phone();
			expect(line().element.closest('[role="grid"]')).toBeNull();
			expect(wrapper.get('[role="grid"]').element.nextElementSibling).toBe(line().element);
			expect(line().attributes("aria-label")).toBe("Selected day");
			expect(line().attributes("aria-live")).toBeUndefined();
			expect(line().findAll("[aria-live]")).toHaveLength(0);
			expect(line().findAll("[data-date]")).toHaveLength(0);
		});
		it("emits select(date, side) from a Pay or Receive button", async () => {
			phone();
			const [pay, receive] = line().findAll("button");
			await pay.trigger("click");
			await receive.trigger("click");
			expect(wrapper.emitted("select")).toEqual([
				["2026-11-11", "Payable"],
				["2026-11-11", "Receivable"],
			]);
		});
		it("says Select a day when the selected date is not drawn", () => {
			phone({ selected: "2027-01-15" });
			expect(line().text()).toBe("Select a day");
			expect(line().findAll("button")).toHaveLength(0);
		});
		it("says No scheduled amounts, with no buttons, for a date without activity", () => {
			phone({ selected: "2026-11-25" });
			expect(line().text()).toContain("No scheduled amounts");
			expect(line().findAll("button")).toHaveLength(0);
		});
		it("says Net not available for a null net", () => {
			const snapshot = novemberSnapshot();
			snapshot.projection.days["2026-11-11"].net = null;
			phone({ snapshot });
			expect(line().text()).toContain("Net not available");
		});
		it.each([
			["loading", { loading: true }, "Loading values…"],
			["a failed load", { loadError: true }, "Not loaded"],
			["no data", {}, "Data unavailable"],
		])("says %s for a date with no entry", (_, props, text) => {
			const snapshot = novemberSnapshot();
			delete snapshot.projection.days["2026-11-11"];
			phone({ snapshot, ...props });
			expect(line().text()).toContain(text);
			expect(line().findAll("button")).toHaveLength(0);
		});
		it.each([
			["a wide month grid", 700, "month"],
			["the phone week view", 360, "week"],
			["the phone list view", 360, "list"],
		])("is not in the DOM in %s", (_, width, mode) => {
			wrapper = mountGrid({ width, props: { mode } });
			expect(wrapper.find(".day-summary").exists()).toBe(false);
			expect(wrapper.find(".phone-caption").exists()).toBe(false);
			expect(wrapper.find(".phone-key").exists()).toBe(false);
		});
	});

	describe("caption and key (AC-13)", () => {
		it("names the INR symbol and the INR units above the grid", () => {
			phone();
			const caption = wrapper.get(".phone-caption");
			expect(caption.text()).toBe("Net per day in ₹ · k thousand · L lakh · Cr crore");
			expect(caption.element.nextElementSibling).toBe(wrapper.get('[role="grid"]').element);
		});
		it("names the dollar symbol and the k, M, B, T units for USD", () => {
			const snapshot = novemberSnapshot();
			snapshot.currency = "USD";
			phone({ snapshot });
			expect(wrapper.get(".phone-caption").text()).toBe(
				"Net per day in $ · k thousand · M million · B billion · T trillion"
			);
			expect(wrapper.get(".phone-key").text()).toContain(
				"1,000 T or more, or does not fit; tap the day"
			);
		});
		it("draws the three shapes with their words, n/a, the cap and the net note", () => {
			phone();
			const key = wrapper.get(".phone-key");
			expect(key.findAll(".mark").map((m) => m.classes()[1])).toEqual([
				"settled",
				"partial",
				"unpaid",
			]);
			expect(key.text()).toContain("Settled");
			expect(key.text()).toContain("n/a net not available");
			expect(key.text()).toContain("\u2014 no amounts or no data");
			expect(key.text()).toContain("No dues");
			expect(key.text()).toContain("Single invoice >50%");
			expect(wrapper.find(".legend").exists()).toBe(false);
			expect(key.text()).toContain("1,000 Cr or more, or does not fit; tap the day");
			expect(key.text()).toContain(
				"Net = scheduled receipts minus scheduled payments, not the closing balance"
			);
		});
	});

	describe("scroll into view (AC-14)", () => {
		const spy = () =>
			vi.spyOn(Element.prototype, "scrollIntoView").mockImplementation(() => {});
		afterEach(() => vi.restoreAllMocks());
		it("scrolls the line after a pointer tap, without animation", async () => {
			Element.prototype.scrollIntoView ??= () => {};
			const scroll = spy();
			phone();
			trigger("2026-11-12").element.dispatchEvent(
				new MouseEvent("click", { bubbles: true, detail: 1 })
			);
			await nextTick();
			await nextTick();
			expect(scroll).toHaveBeenCalledTimes(1);
			expect(scroll.mock.calls[0][0]).toEqual({ block: "nearest", behavior: "auto" });
			expect(scroll.mock.contexts[0]).toBe(line().element);
		});
		it("never scrolls after a keyboard select (click with detail 0)", async () => {
			Element.prototype.scrollIntoView ??= () => {};
			const scroll = spy();
			phone();
			trigger("2026-11-12").element.dispatchEvent(
				new MouseEvent("click", { bubbles: true, detail: 0 })
			);
			await nextTick();
			await nextTick();
			expect(scroll).not.toHaveBeenCalled();
		});
		it("does not scroll for a Pay or Receive button", async () => {
			Element.prototype.scrollIntoView ??= () => {};
			const scroll = spy();
			phone();
			line()
				.findAll("button")[0]
				.element.dispatchEvent(new MouseEvent("click", { bubbles: true, detail: 1 }));
			await nextTick();
			expect(scroll).not.toHaveBeenCalled();
		});
	});
});
