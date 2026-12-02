// frontend/src/lib/agentAvatar.test.js
import { test } from "node:test";
import assert from "node:assert/strict";
import {
	AVATAR_SHAPES,
	AVATAR_COLORS,
	DEFAULT_AVATAR_COLOR,
	avatarShapeClass,
	avatarStyle,
} from "./agentAvatar.js";

test("the stored shapes keep their values and get bubble labels and radii", () => {
	assert.deepEqual(
		AVATAR_SHAPES.map((s) => s.value),
		["circle", "square", "hexagon", "star"]
	);
	assert.deepEqual(
		AVATAR_SHAPES.map((s) => s.label),
		["Bubble", "Soft square", "Pebble", "Drop"]
	);
	const radius = (shape) => avatarStyle({ shape, color: "#112233" }).borderRadius;
	assert.equal(radius("circle"), "50%");
	assert.equal(radius("square"), "36%");
	assert.equal(radius("hexagon"), "58% 42% 52% 48% / 50% 46% 54% 50%");
	assert.equal(radius("star"), "50% 50% 50% 14%");
	assert.equal(avatarStyle({ shape: "star", color: "#112233" }).clipPath, undefined);
	assert.equal(avatarShapeClass("star"), "agent-avatar-star");
});

test("a valid colour is used as the background", () => {
	assert.equal(avatarStyle({ shape: "circle", color: "#AbCdEf" }).backgroundColor, "#AbCdEf");
});

test("an invalid colour falls back to the theme default", () => {
	for (const bad of ["red", "#12345", "#gggggg", "", null, undefined, "#1234567"]) {
		assert.equal(
			avatarStyle({ shape: "circle", color: bad }).backgroundColor,
			DEFAULT_AVATAR_COLOR
		);
	}
});

test("an unknown shape falls back to a bubble", () => {
	assert.equal(avatarShapeClass("blob"), "agent-avatar-circle");
	assert.equal(avatarStyle({ shape: "blob", color: "#112233" }).borderRadius, "50%");
	assert.equal(avatarStyle(null).borderRadius, "50%");
});

test("colour presets are valid hex values", () => {
	for (const c of AVATAR_COLORS) assert.match(c.value, /^#[0-9a-fA-F]{6}$/);
});

test("the bubble is a glossy sweep of the chosen colour with an inner shade and a soft shadow", () => {
	const style = avatarStyle({ shape: "circle", color: "#112233" });
	assert.match(
		style.backgroundImage,
		/^radial-gradient\(circle at 30% 24%, rgba\(255,255,255,0\.55\)/
	);
	assert.match(
		style.backgroundImage,
		/linear-gradient\(150deg, color-mix\(in srgb, #112233 62%, white\), #112233 60%, color-mix\(in srgb, #112233 80%, black\)\)$/
	);
	assert.match(
		style.boxShadow,
		/^inset 0 -0\.06em 0\.12em rgba\(0,0,0,0\.18\), 0 0\.04em 0\.1em color-mix\(in srgb, #112233 30%, transparent\)$/
	);
});
