<template>
	<section
		class="pcal2-panel pcal2-open-panel"
		:aria-label="__('Outstanding')"
		:aria-busy="
			!overview || overview.state === 'calculating' || overview.state === 'preparing'
		"
	>
		<div class="pcal2-panel-head">
			<h2>
				{{ __("Outstanding") }}
				<span v-if="overview?.as_of" class="pcal2-sub">
					{{ __("As of {0}.", [format.stamp(overview.as_of)]) }}
					{{ overview.updating_count > 0 ? __("· updating amounts excluded") : "" }}
				</span>
			</h2>
		</div>
		<div
			v-if="!overview || overview.state === 'calculating'"
			class="pcal2-open-grid"
			aria-hidden="true"
		>
			<div class="pcal2-sk pcal2-panel"></div>
			<div class="pcal2-sk pcal2-panel"></div>
		</div>
		<p v-else-if="overview.state === 'preparing'" class="pcal2-headline-note">
			{{ __("Outstanding balances appear when the preparation above finishes.") }}
		</p>
		<div v-else class="pcal2-open-grid">
			<article v-for="side in SIDES" :key="side" class="pcal2-card">
				<div class="pcal2-ch">
					<h3>{{ invoiceTitle(side) }}</h3>
					<span class="pcal2-side">{{ sideTitle(side) }}</span>
				</div>
				<p v-if="forbidden(overview.access, side)" class="pcal2-reason">
					{{ sideReason(side) }}
				</p>
				<template v-else>
					<div v-for="row in rows(side)" :key="row.request.bucket" class="pcal2-orow">
						<div class="pcal2-nm">
							{{ row.label }}
							<small v-if="row.note">{{ row.note }}</small>
						</div>
						<div class="pcal2-amt">{{ format.money(row.amount) }}</div>
						<button
							type="button"
							class="pcal2-viewbtn"
							:disabled="row.disabled"
							:aria-label="__('View {0} {1} records', [row.label, sideTitle(side)])"
							@click="$emit('open-list', row.request, $event.currentTarget)"
						>
							{{ __("View") }}
						</button>
					</div>
					<div class="pcal2-orow pcal2-tot">
						<div class="pcal2-nm">{{ __("Total Outstanding") }}</div>
						<div class="pcal2-amt">
							{{ format.money(overview.outstanding?.[side]?.total.amount) }}
						</div>
						<span aria-hidden="true"></span>
					</div>
					<AdjustmentsRow
						:figures="overview.outstanding?.[side]?.adjustments"
						:overview="overview"
						:side="side"
						:format="format"
						@open-list="(...args) => $emit('open-list', ...args)"
					/>
				</template>
			</article>
		</div>
	</section>
</template>

<script setup>
import { BUCKETS } from "@/api/paymentCalendarV2";
import { __ } from "@/lib/i18n";
import {
	bucketLabel,
	canOpenList,
	forbidden,
	invoiceTitle,
	openReason,
	sideReason,
	sideTitle,
	SIDES,
} from "./figures";
import AdjustmentsRow from "./AdjustmentsRow.vue";

const props = defineProps({ overview: Object, format: Object });
defineEmits(["open-list"]);

function rows(side) {
	return BUCKETS.flatMap((bucket) => {
		const label = bucketLabel(bucket);
		const figures = props.overview.outstanding?.[side]?.[bucket];
		const request = { kind: "open_bucket", side, bucket };
		const allowed = canOpenList(request, props.overview);
		if (bucket === "no_due_date" && (!allowed || figures?.count === 0)) return [];
		return [
			{
				label,
				request,
				amount: figures?.amount,
				note: !allowed
					? openReason(props.overview.access, side)
					: bucketNote(
							bucket,
							figures,
							props.overview.outstanding?.[side]?.this_month?.to
					  ),
				disabled: !allowed || !(figures?.count > 0),
			},
		];
	});
}

function bucketNote(bucket, figures, monthEnd) {
	if (figures?.count == null) return "";
	const sameMonth = figures.from?.slice(0, 7) === figures.to?.slice(0, 7);
	const from = props.format.reportDate(figures.from);
	const rangeStart =
		sameMonth && figures.from ? props.format.count(Number(figures.from.slice(-2))) : from;
	const to = props.format.reportDate(figures.to);
	const notes = {
		overdue: __("Due before today"),
		this_month: __("Due {0} to {1}", [rangeStart, to]),
		after_this_month: monthEnd
			? __("Due after {0}", [props.format.reportDate(monthEnd)])
			: __("Due from {0}", [from]),
		no_due_date: __("No due date"),
	};
	const count = props.format.count(figures.count);
	return __("{0} · {1}", [
		notes[bucket],
		figures.count === 1 ? __("{0} item", [count]) : __("{0} items", [count]),
	]);
}
</script>
