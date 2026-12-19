<template>
	<!-- Agent warm-up loader (design: canvas "Chat: new chat warm-up", C-24). The Jarvis loader
	     (NewChatLoader.vue) with the agent's own face: an empty glass in the agent colour, filled
	     band by band as the agent's own parts (stacks, connectors, computer, memory, routines)
	     drop in, then the full glossy face. Eyes are sleepy slits while loading, open when full,
	     then blink and look around (the AgentAvatar "thinking" cycle) on the ready screen. -->
	<div
		class="acl"
		:class="{ 'is-awake': awake, 'is-complete': complete }"
		role="status"
		aria-live="polite"
	>
		<div class="acl-stage" aria-hidden="true">
			<span
				v-for="c in shown"
				:key="`${group}-${c.index}`"
				class="acl-chip"
				:style="chipStyle(c)"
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
					v-html="warmIcon(c.kind)"
				/>
				{{ c.label }}
			</span>
			<div ref="markEl" class="acl-mark" :style="{ '--ac': color, '--r': radius }">
				<div class="acl-glass">
					<i
						v-for="(p, i) in parts"
						:key="p.label"
						class="acl-band"
						:class="{ 'is-on': i < filled }"
						:style="{
							bottom: `${(i * 100) / parts.length}%`,
							height: `${100 / parts.length}%`,
							background: warmShade(color, i, parts.length),
						}"
					/>
					<span class="acl-eyes"><i class="acl-eye" /><i class="acl-eye" /></span>
				</div>
				<i class="acl-outline" />
				<AgentAvatar class="acl-face" :avatar="avatar" size="hero" thinking />
			</div>
		</div>
		<span class="acl-word">{{ copy.title }}</span>
		<span class="acl-sub">{{ copy.sub }}</span>
		<!-- A new agent: its real stages, ticked as each one finishes. -->
		<ul v-if="stages.length" class="acl-stages" data-agent-stages>
			<li
				v-for="st in stages"
				:key="st.label"
				class="acl-stage-line"
				:class="`is-${st.state}`"
			>
				<svg
					v-if="st.state === 'done'"
					width="12"
					height="12"
					viewBox="0 0 24 24"
					fill="none"
					stroke="currentColor"
					stroke-width="3"
					stroke-linecap="round"
					stroke-linejoin="round"
				>
					<path d="M20 6L9 17l-5-5" />
				</svg>
				<i v-else class="acl-dot" />
				{{ st.label }}
			</li>
		</ul>
	</div>
</template>

<script setup>
import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";
import AgentAvatar from "@/pages/agents/components/AgentAvatar.vue";
import { avatarRadius, avatarStyle } from "@/lib/agentAvatar";
import { leaveHandoff, warmCopy, warmIcon, warmPlan, warmShade } from "@/lib/agentWarmup";

const props = defineProps({
	// the agentThread state: { agentName, avatar, job, parts }
	agent: { type: Object, required: true },
	slow: { type: Boolean, default: false },
	done: { type: Boolean, default: false },
	// [{label, state: done|active|todo}] of a new agent's first start (lib/agentWarmup warmStages)
	stages: { type: Array, default: () => [] },
});

const FIRST_MS = 800;
const DROP_MS = 2200; // chip lands, its band rises
const HOLD_Y = [-24, 8];

const avatar = computed(() => props.agent.avatar || {});
const color = computed(() => avatarStyle(avatar.value).backgroundColor);
const radius = computed(() => avatarRadius(avatar.value.shape));
const parts = computed(() => props.agent.parts || []);
const plan = computed(() => warmPlan(parts.value));

const group = ref(-1);
const markEl = ref(null);
const filled = ref(0);
const awake = ref(false); // the full face shows
const complete = ref(false); // and the words say ready
const shown = computed(() => (group.value >= 0 ? plan.value.groups[group.value] || [] : []));
const copy = computed(() =>
	warmCopy({
		name: props.agent.agentName,
		parts: parts.value,
		job: props.agent.job,
		slow: props.slow,
		complete: complete.value,
	})
);
let timers = [];

function chipStyle(c) {
	const x = c.side * 150;
	const y = HOLD_Y[Math.floor(c.index / (plan.value.groups[0]?.length || 1)) % 2];
	return {
		"--c": warmShade(color.value, c.index, parts.value.length),
		"--x": `${x}px`,
		"--y": `${y}px`,
	};
}

const at = (ms, fn) => timers.push(setTimeout(fn, ms));
function clearTimers() {
	timers.forEach(clearTimeout);
	timers = [];
}
const doneCount = (g) => plan.value.groups.slice(0, g).reduce((n, x) => n + x.length, 0);

// Every group lands on a timer, the last one too, so the glass is full before "ready" and the
// run keeps moving. "Ready" only plays the finish.
function playTimed() {
	const { groups, step } = plan.value;
	for (let g = 0; g < groups.length; g++) {
		at(FIRST_MS + g * step, () => (group.value = g));
		at(FIRST_MS + g * step + DROP_MS, () => (filled.value = doneCount(g + 1)));
	}
}

// Ready: top up any bands still missing, then the glossy face and the words.
function playFinish() {
	clearTimers();
	group.value = -1;
	const total = parts.value.length;
	let t = 0;
	for (let n = filled.value; n < total; n++, t += 120) at(t, () => (filled.value = n + 1));
	at(t + 350, () => (awake.value = complete.value = true));
}

const reducedMotion = () => window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;

function onDone() {
	if (!reducedMotion()) return playFinish();
	complete.value = true;
}

onMounted(() => {
	if (reducedMotion()) {
		// no fill, no chips: the awake face and the words ("ready" once the chat is)
		filled.value = parts.value.length;
		awake.value = true;
		if (props.done) complete.value = true;
		return;
	}
	playTimed();
	if (props.done) onDone();
});
watch(
	() => props.done,
	(d) => d && !complete.value && onDone()
);
onBeforeUnmount(() => {
	clearTimers();
	if (complete.value && markEl.value) leaveHandoff(markEl.value.getBoundingClientRect());
});
</script>

<style scoped>
.acl {
	height: 100%;
	display: flex;
	flex-direction: column;
	align-items: center;
	justify-content: center;
	gap: 8px;
}
.acl-stage {
	position: relative;
	width: min(540px, 100%);
	height: 200px;
	margin-bottom: 6px;
}
.acl-mark {
	position: absolute;
	left: 50%;
	top: 58%;
	width: 120px;
	height: 120px;
	margin: -60px 0 0 -60px;
	animation: acl-breath 2.4s ease-in-out infinite;
}
.acl-glass {
	position: absolute;
	inset: 0;
	border-radius: var(--r);
	overflow: hidden;
	background: color-mix(in srgb, var(--ac) 8%, var(--surface));
}
/* A soft light sweep over the glass, so a short run never looks stuck. */
.acl-glass::after {
	content: "";
	position: absolute;
	inset: 0;
	background: linear-gradient(
		105deg,
		transparent 35%,
		rgb(255 255 255 / 0.28) 50%,
		transparent 65%
	);
	background-size: 250% 100%;
	animation: acl-sweep 2.6s ease-in-out infinite;
}
@keyframes acl-sweep {
	from {
		background-position: 130% 0;
	}
	to {
		background-position: -130% 0;
	}
}
.acl-outline {
	position: absolute;
	inset: 0;
	border-radius: var(--r);
	border: 2.5px solid var(--ac);
	transition: opacity 0.4s ease;
}
.acl-band {
	position: absolute;
	left: 0;
	right: 0;
	transform: scaleY(0);
	transform-origin: 50% 100%;
	/* The overshoot is the small "splash" as the band lands. */
	transition: transform 0.45s cubic-bezier(0.3, 1.6, 0.5, 1);
}
.acl-band.is-on {
	transform: scaleY(1);
}
/* Sleepy eyes while loading: slits in the agent colour (white on the full face). */
.acl-eyes {
	position: absolute;
	left: 0;
	right: 0;
	top: 38%;
	display: flex;
	justify-content: center;
	gap: 23px;
	transition: opacity 0.3s ease;
}
.acl-eye {
	display: block;
	width: 16px;
	height: 5px;
	border-radius: 999px;
	background: #fff;
	box-shadow: 0 0 0 1.5px var(--ac);
}
/* The full face (glossy blend, awake eyes) takes over when the glass is full. */
.acl-face {
	position: absolute;
	inset: 0;
	width: 100%;
	height: 100%;
	opacity: 0;
	transition: opacity 0.5s ease;
}
.is-awake .acl-face {
	opacity: 1;
	animation: acl-pop 0.5s ease both;
}
.is-awake .acl-eyes,
.is-awake .acl-outline {
	opacity: 0;
}
.acl-chip {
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
	animation: acl-chip 2.4s ease-in-out both;
}
.acl-word {
	font-size: 17px;
	font-weight: 500;
	background: linear-gradient(90deg, var(--text-2) 35%, var(--text) 50%, var(--text-2) 65%);
	background-size: 250% 100%;
	-webkit-background-clip: text;
	background-clip: text;
	color: transparent;
	animation: acl-shimmer 1.8s linear infinite;
}
.is-complete .acl-word {
	animation: none;
	color: var(--text);
	background: none;
}
.acl-stages {
	list-style: none;
	margin: 6px 0 0;
	padding: 0;
	display: flex;
	flex-direction: column;
	gap: 4px;
}
.acl-stage-line {
	display: flex;
	align-items: center;
	gap: 7px;
	font-size: 13px;
	color: var(--text-3);
}
.acl-stage-line.is-done {
	color: var(--text-2);
}
.acl-stage-line.is-active {
	color: var(--text);
}
.acl-dot {
	width: 6px;
	height: 6px;
	margin: 0 3px;
	border-radius: 999px;
	background: currentColor;
}
.acl-stage-line.is-active .acl-dot {
	animation: acl-breath 1.2s ease-in-out infinite;
}
.acl-sub {
	font-size: 13px;
	color: var(--text-2);
	text-align: center;
	max-width: 420px;
}

@keyframes acl-chip {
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
		transform: translate(-50%, -50%) translate(calc(var(--x) * 0.2), -84px) scale(0.55);
	}
	100% {
		opacity: 0;
		transform: translate(-50%, -50%) translate(0, -44px) scale(0.2);
	}
}
@keyframes acl-pop {
	0% {
		transform: scale(0.9);
	}
	60% {
		transform: scale(1.06);
	}
	100% {
		transform: scale(1);
	}
}
@keyframes acl-breath {
	50% {
		transform: scale(1.02);
	}
}
@keyframes acl-shimmer {
	from {
		background-position: 100% 0;
	}
	to {
		background-position: -150% 0;
	}
}

/* Reduced motion: no fill and no chips (the script skips them); still frames only. */
@media (prefers-reduced-motion: reduce) {
	.acl *,
	.acl-word {
		animation: none !important;
		transition: none !important;
	}
	.acl-word {
		color: var(--text);
		background: none;
	}
}
</style>
