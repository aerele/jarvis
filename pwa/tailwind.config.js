import path from "node:path";
import { fileURLToPath } from "node:url";
import frappeUIPreset from "frappe-ui/tailwind";
import { frappeUIContentGlobs } from "../frontend/scripts/frappe-ui-content.mjs";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const SHARED = path.resolve(HERE, "../frontend/src");

// The draft parts the phone shares with the desktop (DraftSheet mounts them through @shared). They
// draw with frappe-ui's Button, Badge, FormControl, Select, DatePicker and Autocomplete, so those
// components' Tailwind classes must be generated here.
const SHARED_DRAFT_FILES = [
	"components/chat/DraftReviewPanel.vue",
	"components/chat/DraftEditForm.vue",
	"components/chat/DraftCard.vue",
	"components/chat/DraftCell.vue",
	"components/chat/DraftRowBlock.vue",
	"components/chat/DraftRowForm.vue",
	"components/chat/DraftLinkMenu.vue",
].map((f) => path.join(SHARED, f));

export default {
	presets: [frappeUIPreset],
	content: [
		"./index.html",
		"./src/**/*.{vue,js}",
		...SHARED_DRAFT_FILES,
		// Only the frappe-ui sources the PWA and those shared parts actually render (the import closure,
		// as the desktop does: see ../frontend/scripts/frappe-ui-content.mjs). Not all of frappe-ui.
		...frappeUIContentGlobs({
			appSrc: [path.join(HERE, "src"), ...SHARED_DRAFT_FILES],
			frappeUIRoot: path.join(HERE, "node_modules", "frappe-ui"),
			globBase: HERE,
		}),
	],
};
