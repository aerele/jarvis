<template>
	<!-- New-chat warm-up loader (design: canvas "Chat: new chat warm-up", liquid fill).
	     The logo starts empty. Skill chips wait beside it, drop in, and each adds a band in
	     the chip's own colour; the colours are steps on the logo gradient. Four arrive on a
	     timer; the fifth waits for the real "ready", then the bands blend into the logo and
	     the star pops. So a slow warm-up rests at four of five, never at a full logo. -->
	<div class="ncl" :class="{ 'is-complete': complete }" role="status" aria-live="polite">
		<div v-if="brand.logoUrl" class="ncl-logo-wrap" aria-hidden="true">
			<img :src="brand.logoUrl" alt="" class="ncl-logo" />
		</div>
		<div v-else class="ncl-stage" aria-hidden="true">
			<span
				v-if="chip >= 0"
				:key="chip"
				class="ncl-chip"
				:class="{ 'is-fast': chipFast }"
				:style="chipStyle(chip)"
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
					v-html="SKILLS[chip].icon"
				/>
				{{ SKILLS[chip].name }}
			</span>
			<div class="ncl-mark">
				<div class="ncl-glass">
					<i
						v-for="(s, i) in SKILLS"
						:key="s.name"
						class="ncl-band"
						:class="{ 'is-on': i < filled }"
						:style="{ bottom: `${i * 20}%`, background: shade(i) }"
					/>
					<i class="ncl-blend" />
					<i class="ncl-shine" />
				</div>
				<i class="ncl-outline" />
				<svg class="ncl-star-o" width="66" height="66" viewBox="0 0 24 24">
					<path
						:d="BRAND_STAR_PATH"
						fill="none"
						stroke="#fff"
						stroke-width="0.9"
						stroke-linejoin="round"
					/>
				</svg>
				<svg class="ncl-star" width="66" height="66" viewBox="0 0 24 24">
					<path :d="BRAND_STAR_PATH" fill="#fff" />
				</svg>
			</div>
		</div>
		<span class="ncl-word">{{ word }}</span>
		<span class="ncl-sub" :style="{ visibility: complete ? 'hidden' : 'visible' }">{{
			sub
		}}</span>
	</div>
</template>

<script setup>
import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { brand } from "@/branding";
import { BRAND_STAR_PATH } from "@/lib/brand";

const props = defineProps({
	slow: { type: Boolean, default: false },
	done: { type: Boolean, default: false },
});

// Lucide-style 24px icons, one per ERP skill area.
const SKILLS = [
	{
		name: "Stock",
		icon: '<path d="M21 8l-9-5-9 5 9 5 9-5z"/><path d="M3 8v8l9 5 9-5V8"/><path d="M12 13v8"/>',
	},
	{ name: "Manufacturing", icon: '<path d="M2 20h20"/><path d="M4 20V10l5 3V10l5 3V6h6v14"/>' },
	{
		name: "Accounts",
		icon: '<path d="M4 4h12a4 4 0 0 1 4 4v12H8a4 4 0 0 1-4-4z"/><path d="M8 9h8M8 13h6"/>',
	},
	{
		name: "HRMS",
		icon: '<circle cx="9" cy="8" r="3"/><path d="M3 20a6 6 0 0 1 12 0"/><path d="M16 5a3 3 0 0 1 0 6"/><path d="M18 20a6 6 0 0 0-2-4.5"/>',
	},
	{ name: "Data Entry", icon: '<path d="M4 20h4L19 9l-4-4L4 16z"/><path d="M14 6l4 4"/>' },
];
const TIMED = 4; // the last skill waits for "ready"
const FIRST_MS = 800;
const STEP_MS = 2350; // one chip: arrive, stay readable ~1.2 s, drop in
const DROP_MS = 2200; // chip lands, its band rises
const HOLD = [
	[-150, -24],
	[150, -24],
	[-150, 8],
	[150, 8],
	[0, -110], // the last one falls straight in from above
];

const chip = ref(-1);
const chipFast = ref(false);
const filled = ref(0);
const complete = ref(false);
const word = computed(() =>
	complete.value ? "Ready" : props.slow ? "Still getting ready" : "Loading your skills"
);
const sub = computed(() =>
	props.slow
		? "You can type now. I will answer as soon as I am ready."
		: "A few seconds, only for a new chat"
);
let timers = [];

// Chip and band share one colour: step i of the logo gradient.
const shade = (i) => `color-mix(in srgb, var(--brand-2) ${i * 25}%, var(--brand-1))`;

function chipStyle(i) {
	return { "--c": shade(i), "--x": `${HOLD[i][0]}px`, "--y": `${HOLD[i][1]}px` };
}

function at(ms, fn) {
	timers.push(setTimeout(fn, ms));
}

function clearTimers() {
	timers.forEach(clearTimeout);
	timers = [];
}

function playTimed() {
	for (let i = 0; i < TIMED; i++) {
		at(FIRST_MS + i * STEP_MS, () => (chip.value = i));
		at(FIRST_MS + i * STEP_MS + DROP_MS, () => (filled.value = i + 1));
	}
}

// Ready: top up any timed bands still missing, drop the last skill in, then seal.
function playFinish() {
	clearTimers();
	chip.value = -1;
	let t = 0;
	for (let i = filled.value; i < TIMED; i++, t += 120) at(t, () => (filled.value = i + 1));
	at(t, () => {
		chipFast.value = true;
		chip.value = TIMED;
	});
	at(t + 550, () => (filled.value = TIMED + 1));
	at(t + 900, () => {
		chip.value = -1;
		complete.value = true;
	});
}

const reducedMotion = () => window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;

onMounted(() => {
	if (reducedMotion()) filled.value = 3;
	else playTimed();
	if (props.done) onDone();
});

function onDone() {
	if (!reducedMotion()) return playFinish();
	filled.value = SKILLS.length;
	complete.value = true;
}

watch(
	() => props.done,
	(d) => d && onDone()
);
onBeforeUnmount(clearTimers);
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
}
.ncl-band {
	position: absolute;
	left: 0;
	right: 0;
	height: 20%;
	transform: scaleY(0);
	transform-origin: 50% 100%;
	/* The overshoot is the small "splash" as the band lands. */
	transition: transform 0.45s cubic-bezier(0.3, 1.6, 0.5, 1);
}
.ncl-band.is-on {
	transform: scaleY(1);
}
.ncl-blend {
	position: absolute;
	inset: 0;
	background: var(--brand-grad);
	opacity: 0;
	transition: opacity 0.5s ease;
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
}
.ncl-outline,
.ncl-shine,
.ncl-star-o {
	transition: opacity 0.4s ease;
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
}
.ncl-star {
	opacity: 0;
}
.is-complete .ncl-blend {
	opacity: 1;
}
.is-complete .ncl-outline,
.is-complete .ncl-shine,
.is-complete .ncl-star-o {
	opacity: 0;
}
.is-complete .ncl-star {
	animation: ncl-pop 0.5s ease both;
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
	animation: ncl-chip 2.4s ease-in-out both;
}
.ncl-chip.is-fast {
	animation: ncl-chip-fast 0.7s ease-in both;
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
.ncl-logo-wrap {
	margin-bottom: 14px;
}
.ncl-logo {
	width: 96px;
	height: 96px;
	object-fit: contain;
	animation: ncl-breath 2.4s ease-in-out infinite;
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
@keyframes ncl-chip-fast {
	0% {
		opacity: 0;
		transform: translate(-50%, -50%) translate(0, -118px) scale(0.9);
	}
	30% {
		opacity: 1;
		transform: translate(-50%, -50%) translate(0, -104px) scale(0.9);
	}
	100% {
		opacity: 0;
		transform: translate(-50%, -50%) translate(0, -44px) scale(0.25);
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

/* Reduced motion: still frames only (the script skips the chips). */
@media (prefers-reduced-motion: reduce) {
	.ncl *,
	.ncl-word {
		animation: none !important;
		transition: none !important;
	}
	.ncl-word {
		color: var(--text);
		background: none;
	}
	.is-complete .ncl-star {
		opacity: 1;
	}
}
</style>
