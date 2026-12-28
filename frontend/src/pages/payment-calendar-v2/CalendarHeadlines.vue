<template>
	<section
		class="pcal2-headlines"
		:aria-label="__('Headline figures')"
		:aria-busy="
			!overview || !book || overview.state === 'calculating' || book.state === 'calculating'
		"
	>
		<article
			v-for="card in cards"
			:key="card.title"
			class="pcal2-headline-card"
			:data-state="card.state"
			:data-side="card.side"
			:data-balance="card.polarity"
			:aria-hidden="card.loading || undefined"
		>
			<template v-if="card.loading">
				<div class="pcal2-headline-title">
					<span class="pcal2-skeleton-mark"></span>
					<span class="pcal2-skeleton-mark"></span>
				</div>
				<div class="pcal2-headline-value">
					<span class="pcal2-skeleton-mark"></span>
				</div>
				<div class="pcal2-headline-breakdown">
					<div v-for="row in 2" :key="row">
						<span class="pcal2-skeleton-mark"></span>
						<span class="pcal2-skeleton-mark"></span>
					</div>
				</div>
				<div class="pcal2-headline-foot">
					<span class="pcal2-skeleton-mark"></span>
					<span class="pcal2-skeleton-mark"></span>
				</div>
			</template>
			<template v-else>
				<div class="pcal2-headline-title">
					<h2>{{ card.title }}</h2>
					<span v-if="card.pill" class="pcal2-metric-state">{{ card.pill }}</span>
					<span v-else class="pcal2-metric-period">{{ card.period }}</span>
				</div>
				<strong class="pcal2-headline-value" :class="{ 'pcal2-text': card.text }">
					<span v-if="card.valueLoading" class="pcal2-skeleton-mark"></span>
					<template v-else>{{ card.value }}</template>
				</strong>
				<p v-if="card.note" class="pcal2-headline-note">{{ card.note }}</p>
				<dl v-if="card.breakdown" class="pcal2-headline-breakdown">
					<div
						v-for="[label, value, side] in card.breakdown"
						:key="label"
						:data-side="side"
					>
						<dt>{{ label }}</dt>
						<dd>{{ format.money(value) }}</dd>
					</div>
				</dl>
				<div class="pcal2-headline-foot">
					<span>{{ card.foot }}</span>
					<button
						v-if="card.request"
						type="button"
						:disabled="card.disabled"
						:aria-label="__('View Invoices: {0}', [card.title])"
						@click="$emit('open-list', card.request, $event.currentTarget)"
					>
						{{ __("View Invoices") }} <span aria-hidden="true">→</span>
					</button>
					<button
						v-else-if="card.breakup"
						type="button"
						aria-haspopup="dialog"
						@click="$emit('breakup', $event.currentTarget)"
					>
						{{ __("View Breakup") }} <span aria-hidden="true">→</span>
					</button>
				</div>
			</template>
		</article>
	</section>
</template>

<script setup>
import { computed } from "vue";
import { __ } from "@/lib/i18n";
import { sign } from "@/lib/paymentCalendar/format";
import {
	balance,
	basisTax,
	basisTitle,
	canOpenList,
	directionTitle,
	emptyMonth,
	forbidden,
	openReason,
	sideReason,
	SIDES,
} from "./figures";

const props = defineProps({
	overview: Object,
	book: Object,
	ym: String,
	basis: String,
	format: Object,
});
defineEmits(["open-list", "breakup"]);
const cards = computed(() => [...SIDES.map(overdueCard), monthCard()]);

function overdueCard(side) {
	const title = side === "payable" ? __("Overdue Payables") : __("Overdue Receivables");
	const { overview, format } = props;
	const request = { kind: "overdue_and_today", side };
	if (!overview || overview.state === "calculating") return loadingCard(title);
	const { access } = overview;
	const figures = overview.cards?.[side];
	const period = __("As of today");
	if (forbidden(access, side)) {
		return {
			title,
			period,
			request,
			disabled: true,
			state: "unavailable",
			pill: __("No access"),
			value: __("Hidden"),
			text: true,
			note: sideReason(side),
			foot: period,
		};
	}
	if (overview.state !== "preparing" && !canOpenList(request, overview)) {
		const note = openReason(access, side);
		return {
			title,
			period,
			request,
			disabled: true,
			state: "unavailable",
			pill: __("Restricted"),
			value: __("Hidden"),
			text: true,
			note,
			foot: period,
		};
	}
	if (overview.state === "preparing") {
		return {
			title,
			period,
			request,
			disabled: true,
			state: "unavailable",
			pill: __("Preparing"),
			valueLoading: true,
			foot: period,
		};
	}
	return {
		title,
		side,
		period,
		request,
		state: sign(figures?.total) > 0 ? "amber" : "green",
		value: format.money(figures?.total),
		breakdown: [
			[__("Overdue"), figures?.overdue],
			[__("Due Today"), figures?.due_today],
		],
		foot: __("Overdue + Due Today"),
	};
}

function monthCard() {
	const { book, basis, format, ym } = props;
	const title = __("Net Difference");
	if (!book?.month) return loadingCard(title);
	const value = book.month.difference[basis];
	const hidden = value == null;
	const partial = SIDES.some((side) => book.access[side].status === "partial");
	return {
		title,
		period: format.date(ym + "-01", { month: "long", year: "numeric" }),
		state: monthState(value, hidden || emptyMonth(book)),
		polarity: balance(value),
		value: format.money(value, { signed: true }),
		text: hidden,
		breakdown: [...SIDES]
			.reverse()
			.map((side) => [directionTitle(side), book.month[side]?.[basis], side]),
		foot: monthFoot(basis, hidden, partial),
		breakup: !SIDES.every((side) => !canOpenList({ kind: "month", side }, book)),
	};
}

function monthState(value, unavailable) {
	if (unavailable) return "unavailable";
	return sign(value) === 0 ? "green" : balance(value);
}

function monthFoot(basis, hidden, partial) {
	const foot = __("Receive − Pay · {0}", [basisTax(basis)]);
	if (partial) return __("{0} · Incomplete data", [foot]);
	return hidden ? basisTitle(basis) : foot;
}

function loadingCard(title) {
	return { title, loading: true, state: "unavailable" };
}
</script>
