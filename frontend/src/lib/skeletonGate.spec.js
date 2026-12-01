import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { defineComponent, h, nextTick, ref } from "vue";
import { mount } from "@vue/test-utils";
import { useSkeletonGate, SKELETON_DELAY_MS, SKELETON_MIN_SHOW_MS } from "./skeletonGate";

const loading = ref(false);
let gate;
const Host = defineComponent({
	props: { opts: { type: Object, default: () => ({}) } },
	setup(props) {
		gate = useSkeletonGate(() => loading.value, props.opts);
		return () => h("i");
	},
});
const mountGate = (opts) => mount(Host, { props: { opts } });
const set = async (v) => {
	loading.value = v;
	await nextTick();
};

beforeEach(() => {
	vi.useFakeTimers();
	loading.value = false;
});
afterEach(() => vi.useRealTimers());

describe("skeleton gate timing", () => {
	it("a load that ends before the delay never shows a skeleton", async () => {
		mountGate();
		await set(true);
		vi.advanceTimersByTime(SKELETON_DELAY_MS - 1);
		expect(gate.visible.value).toBe(false);
		await set(false);
		vi.advanceTimersByTime(1000);
		expect(gate.visible.value).toBe(false);
	});

	it("shows after the delay, not before", async () => {
		mountGate();
		await set(true);
		vi.advanceTimersByTime(SKELETON_DELAY_MS);
		expect(gate.visible.value).toBe(true);
	});

	it("with no delay (the page's first load) it shows at once", async () => {
		mountGate({ delay: 0 });
		await set(true);
		expect(gate.visible.value).toBe(true);
	});

	it("an inline skeleton goes the moment loading ends (it never delays the content)", async () => {
		mountGate({ delay: 0 });
		await set(true);
		await set(false);
		expect(gate.visible.value).toBe(false);
	});

	it("an overlay skeleton that showed stays at least the minimum, then goes", async () => {
		mountGate({ delay: 0, hold: true });
		await set(true);
		vi.advanceTimersByTime(120);
		await set(false);
		expect(gate.visible.value).toBe(true);
		vi.advanceTimersByTime(SKELETON_MIN_SHOW_MS - 120 - 1);
		expect(gate.visible.value).toBe(true);
		vi.advanceTimersByTime(1);
		expect(gate.visible.value).toBe(false);
	});

	it("an overlay skeleton that already showed longer than the minimum goes at once", async () => {
		mountGate({ delay: 0, hold: true });
		await set(true);
		vi.advanceTimersByTime(SKELETON_MIN_SHOW_MS + 50);
		await set(false);
		expect(gate.visible.value).toBe(false);
	});

	it("loading again while the minimum runs keeps it up", async () => {
		mountGate({ delay: 0, hold: true });
		await set(true);
		await set(false);
		await set(true);
		vi.advanceTimersByTime(SKELETON_MIN_SHOW_MS * 2);
		expect(gate.visible.value).toBe(true);
	});
});
