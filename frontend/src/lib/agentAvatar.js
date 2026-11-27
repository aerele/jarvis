// Avatar look of an agent: a shape and a colour from the agent card
// (avatar_shape, avatar_color). Plain functions so a node test can load them.
export const AVATAR_SHAPES = [
	{ label: "Circle", value: "circle" },
	{ label: "Square", value: "square" },
	{ label: "Hexagon", value: "hexagon" },
	{ label: "Star", value: "star" },
];

// Presets for the create dialog (a Select, not a free colour input).
export const AVATAR_COLORS = [
	{ label: "Blue", value: "#2563eb" },
	{ label: "Green", value: "#16a34a" },
	{ label: "Orange", value: "#ea580c" },
	{ label: "Red", value: "#dc2626" },
	{ label: "Purple", value: "#7c3aed" },
	{ label: "Teal", value: "#0d9488" },
	{ label: "Pink", value: "#db2777" },
	{ label: "Gray", value: "#4b5563" },
];

export const DEFAULT_AVATAR_COLOR = "#4b5563";

const HEX = /^#[0-9a-fA-F]{6}$/;
const CLIP = {
	hexagon: "polygon(25% 5%, 75% 5%, 100% 50%, 75% 95%, 25% 95%, 0% 50%)",
	star: "polygon(50% 0%, 61% 35%, 98% 35%, 68% 57%, 79% 91%, 50% 70%, 21% 91%, 32% 57%, 2% 35%, 39% 35%)",
};
const CLASS = { circle: "rounded-full", square: "rounded-md", hexagon: "", star: "" };

export function avatarShapeClass(shape) {
	return shape in CLASS ? CLASS[shape] : CLASS.circle;
}

export function avatarStyle(avatar) {
	const { shape, color } = avatar || {};
	const style = { backgroundColor: HEX.test(color || "") ? color : DEFAULT_AVATAR_COLOR };
	if (CLIP[shape]) style.clipPath = CLIP[shape];
	return style;
}

export function avatarInitial(name) {
	const c = String(name || "").trim().charAt(0);
	return c ? c.toUpperCase() : "?";
}
