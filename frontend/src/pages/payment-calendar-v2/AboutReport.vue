<template>
	<details class="pcal2-method">
		<summary>{{ __("About This Report") }}</summary>
		<div class="pcal2-method-body">
			<p>
				<strong>{{ __("Due Date:") }}</strong>
				{{
					__(
						"Invoice amounts allocated to payment schedule dates, including settled amounts."
					)
				}}
			</p>
			<p>
				<strong>{{ __("Posting Date:") }}</strong>
				{{
					__(
						"Sales and Purchase Invoices grouped by Posting Date. Excludes opening invoices, Journal Entries and other Finance Books."
					)
				}}
			</p>
			<p>
				{{
					__(
						"Invoices with a zero total and internal transfers within your company are not included."
					)
				}}
			</p>
			<p>
				{{ __("Items of a customer or supplier that you cannot open are not shown.") }}
			</p>
			<p>
				<strong>{{ __("Net Difference:") }}</strong>
				{{
					__(
						"Receive minus Pay using the selected P&L Basis. Net Total excludes taxes; Grand Total includes taxes before rounding adjustments. Includes settled invoices. This is not profit/loss or a cash balance."
					)
				}}
			</p>
			<p>
				<strong>{{ __("Outstanding Amount:") }}</strong>
				{{
					__(
						"Unsettled invoice amounts, including taxes. The outstanding summary is as of today, independent of the selected month."
					)
				}}
			</p>
			<p>
				<strong>{{ __("Adjustments:") }}</strong>
				{{
					__(
						"Advances, unallocated payments and return invoices are shown separately, without allocation to calendar dates."
					)
				}}
			</p>
			<p>
				<template v-if="stamp"
					><strong>{{ __("Last Updated:") }}</strong> {{ __("{0}.", [stamp]) }}
				</template>
				{{
					__(
						"Amounts marked Updating are excluded from outstanding totals until available."
					)
				}}
			</p>
		</div>
	</details>
</template>

<script setup>
import { __ } from "@/lib/i18n";
defineProps({ stamp: String });
</script>
