// The accent an agent gives its chat, so agents are easy to tell apart. ACCENT ONLY: the
// strip pill, a 2px header line, the user's own bubble, the send button and the avatar.
// Never a page background or body text. Only the 8 preset colours of lib/agentAvatar.js
// count; an empty or free-hex colour gets no accent. Plain functions so a node test loads them.
import { AVATAR_COLORS } from "./agentAvatar.js";

// Preset colour -> the accent used for the send button (white label) and the header line.
// Every accent keeps at least 4.5:1 contrast with white (WCAG AA for the 14px label).
// Ratios with white: blue 5.17, red 4.83, purple 5.70, gray 7.56 (kept as they are);
// green 3.30 -> #12863d 4.66, orange 3.56 -> #c94c0a 4.64, teal 3.74 -> #0b8278 4.69,
// pink 4.60 -> #d72675 4.75 (darkened). The stored avatar colours stay unchanged.
export const AGENT_ACCENTS = {
	"#2563eb": "#2563eb",
	"#16a34a": "#12863d",
	"#ea580c": "#c94c0a",
	"#dc2626": "#dc2626",
	"#7c3aed": "#7c3aed",
	"#0d9488": "#0b8278",
	"#db2777": "#d72675",
	"#4b5563": "#4b5563",
};

// The accent of a stored colour, or "" when it is not one of the presets.
export function agentAccent(color) {
	const key = String(color || "").toLowerCase();
	const preset = AVATAR_COLORS.some((c) => c.value.toLowerCase() === key);
	return preset ? AGENT_ACCENTS[key] || "" : "";
}

// WCAG contrast of a #rrggbb colour against white.
export function contrastWithWhite(hex) {
	const n = parseInt(String(hex).slice(1), 16);
	const lin = (c) => {
		const s = c / 255;
		return s <= 0.03928 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4;
	};
	const l = 0.2126 * lin(n >> 16) + 0.7152 * lin((n >> 8) & 255) + 0.0722 * lin(n & 255);
	return 1.05 / (l + 0.05);
}

// The CSS variables for the frame root, or null (normal chats, no preset colour). The soft tint
// is mixed with the surface colour of the theme (dark or light), never with a fixed white.
export function agentThemeVars(color) {
	const accent = agentAccent(color);
	if (!accent) return null;
	return {
		"--agent-accent": accent,
		"--agent-accent-soft": `color-mix(in srgb, ${accent} 9%, var(--surface, #fff))`,
	};
}
