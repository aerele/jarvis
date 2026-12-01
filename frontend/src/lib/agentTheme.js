// The accent an agent gives its chat, so agents are easy to tell apart. It replaces the Jarvis
// purple (the --brand-* tokens, --link, the focus ring) inside the agent's chat column, plus the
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

// ---- colour maths (WCAG 2.x relative luminance) --------------------------------------------
const toRgb = (hex) => {
	const n = parseInt(String(hex).slice(1), 16);
	return [n >> 16, (n >> 8) & 255, n & 255];
};
const toHex = (rgb) =>
	"#" +
	rgb
		.map((v) =>
			Math.max(0, Math.min(255, Math.round(v)))
				.toString(16)
				.padStart(2, "0")
		)
		.join("");
const luminance = (hex) => {
	const lin = (c) => {
		const s = c / 255;
		return s <= 0.03928 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4;
	};
	const [r, g, b] = toRgb(hex);
	return 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b);
};
// WCAG contrast of two #rrggbb colours.
export function contrast(a, b) {
	const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x);
	return (hi + 0.05) / (lo + 0.05);
}
// WCAG contrast of a #rrggbb colour against white.
export function contrastWithWhite(hex) {
	return contrast(hex, "#ffffff");
}
// `a` with `t` (0..1) of `b` mixed in.
function mix(a, b, t) {
	const [x, y] = [toRgb(a), toRgb(b)];
	return toHex(x.map((v, i) => v * (1 - t) + y[i] * t));
}

// The chat surface of each theme (theme.js --surface) and the share of the accent in the soft tint.
export const SURFACE = { light: "#ffffff", dark: "#16161a" };
const SOFT = 0.09;
const NEAR_BLACK = "#16161a";

// Move `hex` toward `toward` in 4% steps until `ok(colour)` holds (white or black always end it).
function shift(hex, toward, ok) {
	let out = hex;
	for (let t = 0; t <= 1.0001 && !ok(out); t += 0.04) out = mix(hex, toward, Math.min(t, 1));
	return out;
}

// Everything the agent's chat needs from one preset colour, for one theme. Every pair is checked
// by agentTheme.spec.js for all 8 presets in both themes:
//   solid   fills (send button, ring, spinner mark): 3:1 against the surface
//   onSolid the label on a solid fill: 4.5:1
//   text    links, small labels: 4.5:1 against the surface AND against the soft tint
//   hover   the solid, one step further from its label colour (the label keeps 4.5:1)
//   soft    9% of the solid over the surface
export function agentTokens(color, dark = false) {
	const accent = agentAccent(color);
	if (!accent) return null;
	const surface = dark ? SURFACE.dark : SURFACE.light;
	const lift = dark ? "#ffffff" : "#000000";
	const solid = shift(accent, lift, (c) => contrast(c, surface) >= 3);
	const white = contrast(solid, "#ffffff") >= 4.5;
	const onSolid = white ? "#ffffff" : NEAR_BLACK;
	const hover = mix(solid, white ? "#000000" : "#ffffff", 0.14);
	const softBg = mix(surface, solid, SOFT);
	const text = shift(
		solid,
		lift,
		(c) => contrast(c, surface) >= 4.5 && contrast(c, softBg) >= 4.5
	);
	return { solid, onSolid, hover, text, softBg };
}

// The CSS variables for the frame root, or null (normal chats, no preset colour). They are set
// on the chat root only, so they replace the Jarvis tokens inside the agent's chat and nowhere
// else, and they go away with the root's class when the person leaves the agent thread.
// --agent-accent* are what AgentThreadFrame's rules use; --brand-1/-2/-grad, --link and
// --focus-ring are the Jarvis tokens the chat components already read. --brand-grad is set
// explicitly because main.css resolves it once on :root, so a new --brand-1 would not reach it.
// The soft tint is mixed with the surface colour of the theme, never with a fixed white.
export function agentThemeVars(color, dark = false) {
	const t = agentTokens(color, dark);
	if (!t) return null;
	const light = `color-mix(in srgb, ${t.solid} 65%, white)`;
	return {
		"--agent-accent": t.solid,
		"--agent-accent-hover": t.hover,
		"--agent-accent-soft": `color-mix(in srgb, ${t.solid} 9%, var(--surface, #fff))`,
		"--agent-on-accent": t.onSolid,
		"--agent-accent-text": t.text,
		"--brand-1": light,
		"--brand-2": t.text,
		"--brand-grad": `linear-gradient(135deg, ${light}, ${t.solid})`,
		"--link": t.text,
		"--focus-ring": t.solid,
	};
}
