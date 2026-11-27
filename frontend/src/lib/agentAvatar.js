// Avatar look of an agent: the Jarvis spark on a tile. The agent card only stores the
// tile's shape and colour (avatar_shape, avatar_color). Plain functions so a node test
// can load them.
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
// A burst of 12 points. The inner radius is large enough to hold the spark.
function burst(points, outer, inner) {
	const out = [];
	for (let i = 0; i < points * 2; i++) {
		const r = i % 2 ? inner : outer;
		const a = (Math.PI * i) / points - Math.PI / 2;
		out.push(`${(50 + r * Math.cos(a)).toFixed(1)}% ${(50 + r * Math.sin(a)).toFixed(1)}%`);
	}
	return `polygon(${out.join(", ")})`;
}
const CLIP = {
	hexagon: "polygon(25% 5%, 75% 5%, 100% 50%, 75% 95%, 25% 95%, 0% 50%)",
	star: burst(12, 50, 41),
};
const CLASS = { circle: "rounded-full", square: "rounded-md", hexagon: "", star: "" };

export function avatarShapeClass(shape) {
	return shape in CLASS ? CLASS[shape] : CLASS.circle;
}

// Soft gradient like the brand mark: lighter top-left, the chosen colour bottom-right.
export function avatarStyle(avatar) {
	const { shape, color } = avatar || {};
	const base = HEX.test(color || "") ? color : DEFAULT_AVATAR_COLOR;
	const style = {
		backgroundColor: base,
		backgroundImage: `linear-gradient(135deg, color-mix(in srgb, ${base} 65%, white), ${base})`,
	};
	if (CLIP[shape]) style.clipPath = CLIP[shape];
	return style;
}
