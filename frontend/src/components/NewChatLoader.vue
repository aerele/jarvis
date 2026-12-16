<template>
	<!-- New-chat warm-up loader (design: canvas "Chat: new chat warm-up", liquid fill).
	     The logo starts empty; five skill chips wait beside it, drop in, and each adds a
	     band in its own colour. The colours are steps on the logo gradient, so the full
	     stack already looks like the logo before it blends and the star appears.
	     Progress follows time, not real steps. -->
	<div class="ncl" :class="{ 'is-done': done }" role="status" aria-live="polite">
		<div v-if="brand.logoUrl" class="ncl-logo-wrap" aria-hidden="true">
			<img :src="brand.logoUrl" alt="" class="ncl-logo" />
		</div>
		<div v-else class="ncl-stage" aria-hidden="true">
			<span
				v-for="(s, i) in SKILLS"
				:key="s.name"
				class="ncl-chip"
				:style="chipStyle(i)"
			>
				<svg
					width="14"
					height="14"
					viewBox="0 0 24 24"
					fill="none"
					stroke="currentColor"
					stroke-width="2"
					stroke-linecap="round"
					stroke-linejoin="round"
					v-html="s.icon"
				/>
				{{ s.name }}
			</span>
			<div class="ncl-mark">
				<div class="ncl-glass">
					<i v-for="(s, i) in SKILLS" :key="s.name" class="ncl-band" :style="bandStyle(i)" />
					<i class="ncl-blend" />
					<i class="ncl-shine" />
				</div>
				<i class="ncl-outline" />
				<svg class="ncl-star-o" width="66" height="66" viewBox="0 0 24 24">
					<path :d="BRAND_STAR_PATH" fill="none" stroke="#fff" stroke-width="0.9" stroke-linejoin="round" />
				</svg>
				<svg class="ncl-star" width="66" height="66" viewBox="0 0 24 24">
					<path :d="BRAND_STAR_PATH" fill="#fff" />
				</svg>
			</div>
		</div>
		<span class="ncl-word">{{ slow ? "Still getting ready" : "Loading your skills" }}</span>
		<span class="ncl-sub">
			{{
				slow
					? "You can type now. I will answer as soon as I am ready."
					: "A few seconds, only for a new chat"
			}}
		</span>
	</div>
</template>

<script setup>
import { brand } from "@/branding";
import { BRAND_STAR_PATH } from "@/lib/brand";

defineProps({
	slow: { type: Boolean, default: false },
	done: { type: Boolean, default: false },
});

// Lucide-style 24px icons, one per ERP skill area.
const SKILLS = [
	{ name: "Stock", icon: '<path d="M21 8l-9-5-9 5 9 5 9-5z"/><path d="M3 8v8l9 5 9-5V8"/><path d="M12 13v8"/>' },
	{ name: "Manufacturing", icon: '<path d="M2 20h20"/><path d="M4 20V10l5 3V10l5 3V6h6v14"/>' },
	{ name: "Accounts", icon: '<path d="M4 4h12a4 4 0 0 1 4 4v12H8a4 4 0 0 1-4-4z"/><path d="M8 9h8M8 13h6"/>' },
	{
		name: "HRMS",
		icon: '<circle cx="9" cy="8" r="3"/><path d="M3 20a6 6 0 0 1 12 0"/><path d="M16 5a3 3 0 0 1 0 6"/><path d="M18 20a6 6 0 0 0-2-4.5"/>',
	},
	{ name: "Data Entry", icon: '<path d="M4 20h4L19 9l-4-4L4 16z"/><path d="M14 6l4 4"/>' },
];
const STEP_S = 2.35; // one chip: arrive, stay readable ~1.2 s, drop in
const FIRST_S = 0.8;
const HOLD = [
	[-150, -24],
	[150, -24],
	[-150, 8],
	[150, 8],
	[-150, -8],
];

// Chip and band share one colour: step i of the logo gradient.
const shade = (i) => `color-mix(in srgb, var(--brand-2) ${i * 25}%, var(--brand-1))`;

function chipStyle(i) {
	return {
		"--c": shade(i),
		"--x": `${HOLD[i][0]}px`,
		"--y": `${HOLD[i][1]}px`,
		animationDelay: `${FIRST_S + i * STEP_S}s`,
	};
}

function bandStyle(i) {
	return {
		bottom: `${i * 20}%`,
		background: shade(i),
		animationDelay: `${FIRST_S + i * STEP_S + 2.2}s`,
	};
}
</script>

<style scoped>
.ncl {
	height: 100%;
	display: flex;
	flex-direction: column;
	align-items: center;
	justify-content: center;
	gap: 8px;
}
.ncl-stage {
	position: relative;
	width: min(540px, 100%);
	height: 200px;
	margin-bottom: 6px;
}
.ncl-mark {
	position: absolute;
	left: 50%;
	top: 58%;
	width: 120px;
	height: 120px;
	margin: -60px 0 0 -60px;
	animation: ncl-breath 2.4s ease-in-out infinite;
}
.ncl-glass {
	position: absolute;
	inset: 0;
	border-radius: 28px;
	overflow: hidden;
	background: color-mix(in srgb, var(--brand-2) 6%, var(--surface));
}
.ncl-outline {
	position: absolute;
	inset: 0;
	border-radius: 28px;
	padding: 2.5px;
	background: var(--brand-grad);
	/* Gradient ring: paint the gradient, then cut the inner box out. */
	-webkit-mask: linear-gradient(#000 0 0) content-box, linear-gradient(#000 0 0);
	-webkit-mask-composite: xor;
	mask-composite: exclude;
	animation: ncl-fade-out 0.4s ease 13s both;
}
.ncl-band {
	position: absolute;
	left: 0;
	right: 0;
	height: 20%;
	transform: scaleY(0);
	transform-origin: 50% 100%;
	animation: ncl-rise 0.7s ease-out both;
}
.ncl-blend {
	position: absolute;
	inset: 0;
	background: var(--brand-grad);
	opacity: 0;
	animation: ncl-fade-in 0.6s ease 12.6s both;
}
.ncl-shine {
	position: absolute;
	left: 14px;
	top: 10px;
	width: 16px;
	height: 70px;
	border-radius: 10px;
	background: linear-gradient(180deg, rgb(255 255 255 / 0.6), rgb(255 255 255 / 0));
	transform: rotate(18deg);
	animation: ncl-fade-out 0.4s ease 12.8s both;
}
.ncl-star-o,
.ncl-star {
	position: absolute;
	left: 50%;
	top: 50%;
	margin: -33px 0 0 -33px;
}
.ncl-star-o {
	opacity: 0.8;
	animation: ncl-fade-out 0.3s ease 13.1s both;
}
.ncl-star {
	opacity: 0;
	animation: ncl-pop 0.5s ease 13.2s both;
}
.ncl-chip {
	position: absolute;
	left: 50%;
	top: 58%;
	display: inline-flex;
	align-items: center;
	gap: 7px;
	white-space: nowrap;
	font-size: 13px;
	font-weight: 600;
	line-height: 1;
	padding: 7px 12px 7px 9px;
	border-radius: 999px;
	color: #fff;
	background: var(--c);
	box-shadow: 0 6px 16px color-mix(in srgb, var(--c) 35%, transparent);
	opacity: 0;
	animation: ncl-chip 2.4s ease-in-out both;
}
.ncl-word {
	font-size: 17px;
	font-weight: 500;
	background: linear-gradient(90deg, var(--text-2) 35%, var(--text) 50%, var(--text-2) 65%);
	background-size: 250% 100%;
	-webkit-background-clip: text;
	background-clip: text;
	color: transparent;
	animation: ncl-shimmer 1.8s linear infinite;
}
.ncl-sub {
	font-size: 13px;
	color: var(--text-2);
}
.ncl-logo {
	width: 96px;
	height: 96px;
	object-fit: contain;
	animation: ncl-breath 2.4s ease-in-out infinite;
}
.ncl-logo-wrap {
	margin-bottom: 14px;
}

/* Ready early: skip to the full logo. */
.is-done .ncl-chip {
	display: none;
}
.is-done .ncl-band,
.is-done .ncl-blend,
.is-done .ncl-star {
	animation: none;
	transform: none;
	opacity: 1;
}
.is-done .ncl-outline,
.is-done .ncl-shine,
.is-done .ncl-star-o {
	animation: none;
	opacity: 0;
}

@keyframes ncl-chip {
	0% {
		opacity: 0;
		transform: translate(-50%, -50%) translate(calc(var(--x) * 1.15), var(--y)) scale(0.9);
	}
	15%,
	66% {
		opacity: 1;
		transform: translate(-50%, -50%) translate(var(--x), var(--y)) scale(1);
	}
	85% {
		opacity: 1;
		transform: translate(-50%, -50%) translate(0, -84px) scale(0.55);
	}
	100% {
		opacity: 0;
		transform: translate(-50%, -50%) translate(0, -44px) scale(0.2);
	}
}
@keyframes ncl-rise {
	0% {
		transform: scaleY(0);
	}
	55% {
		transform: scaleY(1.15);
	}
	100% {
		transform: scaleY(1);
	}
}
@keyframes ncl-fade-in {
	to {
		opacity: 1;
	}
}
@keyframes ncl-fade-out {
	to {
		opacity: 0;
	}
}
@keyframes ncl-pop {
	0% {
		opacity: 0;
		transform: scale(0.5);
	}
	60% {
		opacity: 1;
		transform: scale(1.15);
	}
	100% {
		opacity: 1;
		transform: scale(1);
	}
}
@keyframes ncl-breath {
	50% {
		transform: scale(1.02);
	}
}
@keyframes ncl-shimmer {
	from {
		background-position: 100% 0;
	}
	to {
		background-position: -150% 0;
	}
}

/* Reduced motion: one still frame, three bands in, no chips. */
@media (prefers-reduced-motion: reduce) {
	.ncl *,
	.ncl-word {
		animation: none !important;
	}
	.ncl-chip {
		display: none;
	}
	.ncl-band:nth-of-type(-n + 3) {
		transform: none;
	}
	.ncl-word {
		color: var(--text);
		background: none;
	}
}
</style>
