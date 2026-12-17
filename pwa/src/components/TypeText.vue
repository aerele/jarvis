<script setup>
// Types `text` in one letter at a time, with a caret that blinks and then fades.
// The letters still to come are in the DOM but transparent: the line wraps the same
// from the first frame (no jump), and screen readers and textContent get the whole
// text at once. Reduced motion shows it all straight away.
import { onBeforeUnmount, onMounted, ref, watch } from "vue";

const props = defineProps({
	text: { type: String, required: true },
	// Lets the screen's fade-in land first.
	delay: { type: Number, default: 220 },
	// The whole line takes this long, however long the name is.
	duration: { type: Number, default: 1500 },
});

const shown = ref(0);
const typing = ref(false);
let timer = null;

function stop() {
	clearTimeout(timer);
	timer = null;
}

function start() {
	stop();
	if (window.matchMedia?.("(prefers-reduced-motion: reduce)").matches) {
		shown.value = props.text.length;
		return;
	}
	shown.value = 0;
	typing.value = true;
	const perChar = props.duration / Math.max(props.text.length, 1);
	const tick = () => {
		shown.value += 1;
		if (shown.value < props.text.length) timer = setTimeout(tick, perChar);
		else typing.value = false;
	};
	timer = setTimeout(tick, props.delay);
}

onMounted(start);
onBeforeUnmount(stop);
// A new text (the hour turned, the name loaded) shows at once rather than retyping.
watch(
	() => props.text,
	() => {
		stop();
		typing.value = false;
		shown.value = props.text.length;
	}
);
</script>

<template>
	<span class="jv-type"
		>{{ text.slice(0, shown)
		}}<span class="jv-type-caret" :class="{ 'is-done': !typing }" aria-hidden="true" /><span
			class="jv-type-rest"
			>{{ text.slice(shown) }}</span
		></span
	>
</template>

<style scoped>
.jv-type-rest {
	color: transparent;
}
/* Zero width, so the caret never pushes the letters around. */
.jv-type-caret {
	display: inline-block;
	width: 0;
	height: 0.9em;
	margin-right: -2px;
	border-left: 2px solid var(--accent);
	vertical-align: -0.08em;
}
.jv-type-caret.is-done {
	animation: jv-caret-out 1.2s steps(1, end) forwards;
}
@keyframes jv-caret-out {
	0%,
	50% {
		opacity: 0;
	}
	25%,
	75% {
		opacity: 1;
	}
	100% {
		opacity: 0;
	}
}
@media (prefers-reduced-motion: reduce) {
	.jv-type-caret {
		display: none;
	}
}
</style>
