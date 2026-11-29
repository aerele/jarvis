// The Agents screen (an agent thread, or /agents) asks the app shell for a clean view: the left
// sidebar collapses. It uses the shell's "spacious view" request, which never touches the saved
// sidebar preference, treats a hand toggle while it is active as a peek that lasts until the
// request ends, and leaves narrow screens to the shell. Leaving restores the saved state.
//
// Two screens ask (the thread frame and /agents), and the frame lets go and asks again while
// the person switches agents, so asks are counted and a release from the frame is delayed:
// the peek survives a switch. A release because the screen is gone is immediate, so the next
// page (the Dashboards ask the same flag) starts from a clean flag.
import { useShellStore } from "@/stores/shell";

const LET_GO_MS = 300;
let holders = 0;
let timer = null;

export function enterAgentsScreen() {
	clearTimeout(timer);
	timer = null;
	holders += 1;
	if (holders === 1) useShellStore().setSpaciousView(true);
}

export function leaveAgentsScreen({ immediate = false } = {}) {
	holders = Math.max(0, holders - 1);
	if (holders > 0) return;
	const release = () => {
		timer = null;
		if (holders === 0) useShellStore().setSpaciousView(false);
	};
	clearTimeout(timer);
	if (immediate) release();
	else timer = setTimeout(release, LET_GO_MS);
}

// For specs: no asks, no pending release.
export function resetAgentsScreen() {
	clearTimeout(timer);
	timer = null;
	holders = 0;
}
