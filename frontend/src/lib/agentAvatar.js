// Avatar look of an agent: a glossy bubble with a face. The agent card only stores the
// bubble's shape and colour (avatar_shape, avatar_color). Plain functions so a node test
// can load them.
export const AVATAR_SHAPES = [
	{ label: "Bubble", value: "circle" },
	{ label: "Soft square", value: "square" },
	{ label: "Pebble", value: "hexagon" },
	{ label: "Drop", value: "star" },
];

// Presets for the create dialog (a Select, not a free colour input).
export const AVATAR_COLORS = [
	{ label: "Teal", value: "#0d9488" },
	{ label: "Violet", value: "#7c3aed" },
	{ label: "Pink", value: "#db2777" },
	{ label: "Coral", value: "#f0765a" },
	{ label: "Olive", value: "#6b7a1f" },
	{ label: "Plum", value: "#a24c9a" },
	{ label: "Sand", value: "#b08a5a" },
	{ label: "Slate", value: "#4b5563" },
];

// Teal is the default face colour of a new agent.
export const DEFAULT_AVATAR_COLOR = "#0d9488";

const HEX = /^#[0-9a-fA-F]{6}$/;
// Soft border-radius shapes. The stored values stay circle/square/hexagon/star.
const RADIUS = {
	circle: "50%",
	square: "36%",
	hexagon: "58% 42% 52% 48% / 50% 46% 54% 50%",
	star: "50% 50% 50% 14%",
};

export function avatarShapeClass(shape) {
	return "agent-avatar-" + (shape in RADIUS ? shape : "circle");
}

export function avatarRadius(shape) {
	return shape in RADIUS ? RADIUS[shape] : RADIUS.circle;
}

// A glossy bubble: a white highlight top-left, a light-to-dark sweep of the chosen colour, a soft
// inner shade and a soft coloured outer shadow. All lengths are in em, and the component sets
// its font-size to its pixel size, so one style scales to every size.
export function avatarStyle(avatar) {
	const { shape, color } = avatar || {};
	const c = HEX.test(color || "") ? color : DEFAULT_AVATAR_COLOR;
	return {
		backgroundColor: c,
		backgroundImage:
			"radial-gradient(circle at 30% 24%, rgba(255,255,255,0.55), rgba(255,255,255,0) 0.32em), " +
			`linear-gradient(150deg, color-mix(in srgb, ${c} 62%, white), ${c} 60%, color-mix(in srgb, ${c} 80%, black))`,
		boxShadow: `inset 0 -0.06em 0.12em rgba(0,0,0,0.18), 0 0.04em 0.1em color-mix(in srgb, ${c} 30%, transparent)`,
		borderRadius: avatarRadius(shape),
	};
}
