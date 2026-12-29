<template>
	<button
		type="button"
		class="pcal2-day"
		:class="{
			'pcal2-day-week': variant === 'week',
			'pcal2-we': weekend,
			'pcal2-today': today,
			'pcal2-sel': selected,
		}"
		:data-date="date"
		:data-balance="tint"
		:tabindex="tabStop ? 0 : -1"
		:aria-current="today ? 'date' : undefined"
		aria-haspopup="dialog"
		:aria-label="label"
		@click="$emit('open', $event.currentTarget)"
	>
		<span class="pcal2-day-heading">
			<span class="pcal2-dn">{{ format.count(Number(date.slice(-2))) }}</span>
			<span v-if="variant === 'week'" class="pcal2-day-weekday">{{ weekdayLabel }}</span>
		</span>
		<span v-if="hidden" class="pcal2-hid">{{ __("Hidden") }}</span>
		<template v-else>
			<span
				v-for="group in groups"
				:key="group.label"
				class="pcal2-tile-balances"
				:class="{ 'pcal2-outstanding': group.open }"
			>
				<span class="pcal2-tile-outstanding-label">{{ group.label }}</span>
				<span
					v-for="row in group.rows"
					:key="row.label"
					class="pcal2-tile-balance"
					:data-side="row.side"
					:title="previewed ? undefined : row.title"
				>
					<span class="pcal2-tile-party">{{ row.label }}</span>
					<b :class="{ 'pcal2-updtxt': row.updating || row.preparing }">{{
						row.text
					}}</b>
				</span>
			</span>
			<span
				class="pcal2-tile-net"
				:data-balance="polarity"
				:title="
					previewed
						? undefined
						: __('Receive {0} − Pay {0} · {1}', [basisTitle(basis), basisTax(basis)])
				"
			>
				<span class="pcal2-tile-net-label">{{ __("Net") }}</span>
				<span class="pcal2-tile-amount">{{ net }}</span>
			</span>
		</template>
	</button>
</template>

<script setup>
import { computed } from "vue";
import { __ } from "@/lib/i18n";
import { dayAriaLabel } from "./dayAriaLabel";
import { weekday } from "./calendarDates";
import {
	balance,
	basisMasked,
	basisTax,
	basisTitle,
	directionTitle,
	emptyDay,
	hasInvoices,
	openFigure,
	SIDES,
} from "./figures";
import { previewSides } from "./useDayPreview";

const props = defineProps({
	date: String,
	day: Object,
	book: Object,
	basis: String,
	format: Object,
	today: Boolean,
	selected: Boolean,
	tabStop: Boolean,
	variant: { type: String, default: "month" },
	weekdayLabel: String,
});
defineEmits(["open"]);
const weekend = computed(() => [0, 6].includes(weekday(props.date)));
const hidden = computed(() => SIDES.every((side) => basisMasked(props.book, side)));
// The hover popup shows the full figures, so a native tooltip would cover it.
const previewed = computed(() => previewSides(props.date, props.day, props.book).length > 0);
const difference = computed(() => props.day?.difference?.[props.basis]);
const polarity = computed(() => balance(difference.value));
const tint = computed(() => (hasInvoices(props.day) ? polarity.value : undefined));
const net = computed(() =>
	difference.value != null && emptyDay(props.day, props.book?.access)
		? __("–")
		: props.format.money(difference.value, { compact: true, signed: true })
);
const label = computed(() =>
	dayAriaLabel(props.date, props.day, props.book, props.basis, props.format)
);
const groups = computed(() => [
	{ label: __("Grand Total"), rows: SIDES.map(fullRow) },
	{
		label: __("Outstanding"),
		open: true,
		rows: SIDES.map((side) => {
			const figure = openFigure(props.day?.[side], props.book, side, props.format, {
				tile: true,
			});
			return {
				side,
				label: directionTitle(side),
				...figure,
				title: figure.title ?? figure.text,
			};
		}),
	},
]);

function fullRow(side) {
	const figures = props.day?.[side];
	const value = figures?.grand;
	const label = directionTitle(side);
	return {
		side,
		label,
		text:
			value != null && figures.count === 0
				? __("–")
				: props.format.money(value, { compact: true }),
		title: __("Grand Total {0}: {1}", [label, props.format.money(value)]),
	};
}
</script>
