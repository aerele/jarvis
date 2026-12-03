import { mount } from "@vue/test-utils";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { defineComponent, h, nextTick, ref } from "vue";
import { useFigureFit } from "./useFigureFit";

// A host with one `.grid` and two figures: a value, and a cap (the cap text is empty for a
// figure that has none, like n/a).
const Host = defineComponent({
	props: { active: { type: Boolean, default: true } },
	setup(props, { expose }) {
		const root = ref(null);
		const tick = ref(0);
		const fit = useFigureFit(root, () => props.active, [tick]);
		expose({ run: fit.run, bump: () => tick.value++ });
		const figure = (value, cap) =>
			h("span", { class: "net-short" }, [
				h("span", { class: "value" }, value),
				h("span", { class: "cap" }, cap),
			]);
		return () =>
			h("section", { ref: root }, [
				h("div", { class: "grid" }, [figure("−999Cr", "▼"), figure("n/a", "")]),
			]);
	},
});

class FakeObserver {
	static all = [];
	constructor(callback) {
		this.callback = callback;
		this.targets = new Set();
		this.disconnected = false;
		FakeObserver.all.push(this);
	}
	observe(el) {
		this.targets.add(el);
	}
	disconnect() {
		this.disconnected = true;
		this.targets.clear();
	}
}

const setWidths = (wrapper, list) => {
	const figures = wrapper.findAll(".net-short");
	const rect = (width) => ({ width, height: 10, left: 0, top: 0, right: width, bottom: 10 });
	list.forEach(([valueWidth, boxWidth], i) => {
		figures[i].find(".value").element.getBoundingClientRect = () => rect(valueWidth);
		figures[i].element.getBoundingClientRect = () => rect(boxWidth);
	});
};

describe("useFigureFit", () => {
	let wrapper;
	beforeEach(() => {
		FakeObserver.all = [];
		vi.stubGlobal("ResizeObserver", FakeObserver);
	});
	afterEach(() => {
		wrapper?.unmount();
		vi.unstubAllGlobals();
		delete document.fonts;
	});
	const mountHost = (props = {}) => {
		wrapper = mount(Host, { props, attachTo: document.body });
		return wrapper;
	};

	it("leaves a figure that fits alone", () => {
		mountHost();
		setWidths(wrapper, [
			[30, 35],
			[10, 35],
		]);
		wrapper.vm.run();
		expect(wrapper.findAll(".too-wide")).toHaveLength(0);
	});

	it("marks a figure whose value is wider than its box, and only that figure", () => {
		mountHost();
		setWidths(wrapper, [
			[40, 35],
			[10, 35],
		]);
		wrapper.vm.run();
		const figures = wrapper.findAll(".net-short");
		expect(figures[0].classes()).toContain("too-wide");
		expect(figures[1].classes()).not.toContain("too-wide");
	});

	it("compares fractional widths: a value 0.4 px wider than its box is marked", () => {
		mountHost();
		setWidths(wrapper, [
			[35.4, 35],
			[10, 35],
		]);
		wrapper.vm.run();
		expect(wrapper.findAll(".net-short")[0].classes()).toContain("too-wide");
	});

	it("never marks a figure that has no cap to show instead (n/a)", () => {
		mountHost();
		setWidths(wrapper, [
			[10, 35],
			[90, 35],
		]);
		wrapper.vm.run();
		expect(wrapper.findAll(".net-short")[1].classes()).not.toContain("too-wide");
	});

	it("decides from widths that its own class change does not alter, so a re-run never flips it", () => {
		mountHost();
		setWidths(wrapper, [
			[40, 35],
			[10, 35],
		]);
		const states = [];
		for (let i = 0; i < 5; i++) {
			wrapper.vm.run();
			states.push(
				wrapper.findAll(".net-short").map((f) => f.classes().includes("too-wide"))
			);
		}
		expect(new Set(states.map((state) => state.join())).size).toBe(1);
	});

	it("removes the mark when the figure fits again", () => {
		mountHost();
		setWidths(wrapper, [
			[40, 35],
			[10, 35],
		]);
		wrapper.vm.run();
		expect(wrapper.findAll(".too-wide")).toHaveLength(1);
		setWidths(wrapper, [
			[30, 35],
			[10, 35],
		]);
		wrapper.vm.run();
		expect(wrapper.findAll(".too-wide")).toHaveLength(0);
	});

	it("observes the grid and every value, and runs again when one resizes", () => {
		mountHost();
		const observer = FakeObserver.all.at(-1);
		const targets = [...observer.targets].map((el) => el.className);
		expect(targets).toEqual(["grid", "value", "value"]);
		setWidths(wrapper, [
			[40, 35],
			[10, 35],
		]);
		observer.callback([]);
		expect(wrapper.findAll(".too-wide")).toHaveLength(1);
	});

	it("runs again after a render of the watched sources", async () => {
		mountHost();
		setWidths(wrapper, [
			[40, 35],
			[10, 35],
		]);
		wrapper.vm.bump();
		await nextTick();
		await nextTick();
		expect(wrapper.findAll(".too-wide")).toHaveLength(1);
	});

	it("runs again when the fonts finish loading", async () => {
		const listeners = {};
		let ready;
		Object.defineProperty(document, "fonts", {
			configurable: true,
			value: {
				ready: new Promise((resolve) => (ready = resolve)),
				addEventListener: (name, fn) => (listeners[name] = fn),
				removeEventListener: (name, fn) =>
					listeners[name] === fn && delete listeners[name],
			},
		});
		mountHost();
		setWidths(wrapper, [
			[40, 35],
			[10, 35],
		]);
		expect(wrapper.findAll(".too-wide")).toHaveLength(0);
		listeners.loadingdone();
		expect(wrapper.findAll(".too-wide")).toHaveLength(1);
		setWidths(wrapper, [
			[30, 35],
			[10, 35],
		]);
		ready();
		await Promise.resolve();
		await Promise.resolve();
		expect(wrapper.findAll(".too-wide")).toHaveLength(0);
		wrapper.unmount();
		expect(listeners.loadingdone).toBeUndefined();
		wrapper = null;
	});

	it("stops observing and clears nothing it should not when the view is not active", async () => {
		mountHost({ active: false });
		expect(FakeObserver.all.every((o) => o.targets.size === 0)).toBe(true);
		setWidths(wrapper, [
			[40, 35],
			[10, 35],
		]);
		wrapper.vm.run();
		expect(wrapper.findAll(".too-wide")).toHaveLength(0);
	});

	it("disconnects its observer on unmount", () => {
		mountHost();
		const observer = FakeObserver.all.at(-1);
		wrapper.unmount();
		wrapper = null;
		expect(observer.disconnected).toBe(true);
	});

	it("still runs once per render without a ResizeObserver", async () => {
		vi.stubGlobal("ResizeObserver", undefined);
		mountHost();
		setWidths(wrapper, [
			[40, 35],
			[10, 35],
		]);
		wrapper.vm.bump();
		await nextTick();
		await nextTick();
		expect(wrapper.findAll(".too-wide")).toHaveLength(1);
	});
});
