import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";

const shell = vi.hoisted(() => ({ setSpaciousView: vi.fn() }));
vi.mock("@/stores/shell", () => ({ useShellStore: () => shell }));

import { enterAgentsScreen, leaveAgentsScreen, resetAgentsScreen } from "./agentsScreen";

beforeEach(() => {
	vi.useFakeTimers();
	resetAgentsScreen();
	shell.setSpaciousView.mockReset();
});
afterEach(() => vi.useRealTimers());

describe("agentsScreen", () => {
	it("asks the shell for a clean view once, however many screens ask", () => {
		enterAgentsScreen();
		enterAgentsScreen();
		expect(shell.setSpaciousView).toHaveBeenCalledTimes(1);
		expect(shell.setSpaciousView).toHaveBeenCalledWith(true);
	});

	it("lets go only when the last screen has left", () => {
		enterAgentsScreen();
		enterAgentsScreen();
		leaveAgentsScreen({ immediate: true });
		expect(shell.setSpaciousView).not.toHaveBeenCalledWith(false);
		leaveAgentsScreen({ immediate: true });
		expect(shell.setSpaciousView).toHaveBeenLastCalledWith(false);
	});

	it("a delayed leave waits, and asking again within the delay cancels it", () => {
		enterAgentsScreen();
		leaveAgentsScreen();
		vi.advanceTimersByTime(100);
		enterAgentsScreen();
		vi.advanceTimersByTime(1000);
		expect(shell.setSpaciousView).not.toHaveBeenCalledWith(false);
	});

	it("a delayed leave lets go after the delay", () => {
		enterAgentsScreen();
		leaveAgentsScreen();
		expect(shell.setSpaciousView).not.toHaveBeenCalledWith(false);
		vi.advanceTimersByTime(400);
		expect(shell.setSpaciousView).toHaveBeenLastCalledWith(false);
	});

	it("an immediate leave drops a pending delayed one, so the next page starts clean", () => {
		enterAgentsScreen();
		leaveAgentsScreen();
		enterAgentsScreen();
		leaveAgentsScreen({ immediate: true });
		expect(shell.setSpaciousView).toHaveBeenLastCalledWith(false);
		// a page that asks right after (the Dashboards) is not undone by a stray timer
		shell.setSpaciousView.mockClear();
		shell.setSpaciousView(true);
		vi.advanceTimersByTime(1000);
		expect(shell.setSpaciousView).toHaveBeenCalledTimes(1);
	});
});
