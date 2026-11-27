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

test("every shape maps to a class or a clip path", () => {
	assert.deepEqual(
		AVATAR_SHAPES.map((s) => s.value),
		["circle", "square", "hexagon", "star"]
	);
	assert.equal(avatarShapeClass("circle"), "rounded-full");
	assert.equal(avatarShapeClass("square"), "rounded-md");
	assert.equal(avatarShapeClass("hexagon"), "");
	assert.match(avatarStyle({ shape: "hexagon", color: "#112233" }).clipPath, /polygon/);
	assert.match(avatarStyle({ shape: "star", color: "#112233" }).clipPath, /polygon/);
	assert.equal(avatarStyle({ shape: "circle", color: "#112233" }).clipPath, undefined);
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

test("an unknown shape falls back to a circle", () => {
	assert.equal(avatarShapeClass("blob"), "rounded-full");
	assert.equal(avatarStyle({ shape: "blob", color: "#112233" }).clipPath, undefined);
});

test("colour presets are valid hex values", () => {
	for (const c of AVATAR_COLORS) assert.match(c.value, /^#[0-9a-fA-F]{6}$/);
});

test("the tile is a soft gradient of the chosen colour", () => {
	const style = avatarStyle({ shape: "circle", color: "#112233" });
	assert.match(
		style.backgroundImage,
		/^linear-gradient\(135deg, color-mix\(in srgb, #112233 65%, white\), #112233\)$/
	);
});

test("the star is a many-pointed burst", () => {
	const points =
		avatarStyle({ shape: "star", color: "#112233" }).clipPath.match(/%/g).length / 2;
	assert.equal(points, 24);
});
