<template>
	<Dialog v-model="open" :options="{ title: __('How Behavioural Learning works'), size: '2xl' }">
		<template #body-content>
			<div class="flex flex-col gap-5 text-p-base text-ink-gray-8">
				<section>
					<h3 class="mb-1 text-base font-semibold text-ink-gray-9">
						{{ __("1. What it does") }}
					</h3>
					<p>
						{{
							__(
								'Every night, inside the time window you set, it looks at your past documents (usually the last 18 months) and finds habits your team repeats. For example: "invoices for LRN Distributors customers use LRN Net 45".'
							)
						}}
					</p>
				</section>

				<section>
					<h3 class="mb-1 text-base font-semibold text-ink-gray-9">
						{{ __("2. How it decides") }}
					</h3>
					<ul class="list-disc space-y-1 pl-5">
						<li>
							{{
								__(
									"It counts real, submitted documents. No AI is used to find habits."
								)
							}}
						</li>
						<li>
							{{
								__(
									"A habit needs enough documents (usually 20 or more) and the same value almost every time (usually 90-95%)."
								)
							}}
						</li>
						<li>
							{{
								__(
									"It checks the last 90 days too. If people recently changed their habit, the old value is not used."
								)
							}}
						</li>
					</ul>
				</section>

				<section>
					<h3 class="mb-1 text-base font-semibold text-ink-gray-9">
						{{ __("3. Where findings go") }}
					</h3>
					<!-- scrolls sideways on a phone instead of overflowing the dialog -->
					<div class="overflow-x-auto">
						<table class="w-full min-w-[480px] border-collapse text-sm">
							<thead>
								<tr class="border-b text-left text-ink-gray-6">
									<th class="py-1.5 pr-3 font-medium">{{ __("Finding") }}</th>
									<th class="py-1.5 pr-3 font-medium">{{ __("Example") }}</th>
									<th class="py-1.5 font-medium">{{ __("What happens") }}</th>
								</tr>
							</thead>
							<tbody>
								<tr class="align-top">
									<td class="py-1.5 pr-3">{{ __("Company-wide habit") }}</td>
									<td class="py-1.5 pr-3">
										{{ __("Naming series, letter head, warehouse") }}
									</td>
									<td class="py-1.5">
										{{
											__(
												'Waits in Review > Skill candidates. "Apply to skills" makes {0} follow it for everyone.',
												[brand.agentName]
											)
										}}
									</td>
								</tr>
							</tbody>
						</table>
					</div>
				</section>

				<section>
					<h3 class="mb-1 text-base font-semibold text-ink-gray-9">
						{{ __("4. Staying correct") }}
					</h3>
					<ul class="list-disc space-y-1 pl-5">
						<li>
							{{ __("Findings are re-checked every night against new documents.") }}
						</li>
					</ul>
				</section>
			</div>
		</template>
	</Dialog>
</template>

<script setup>
// LearningGuide - a short, doc-style explainer of Behavioural Learning, opened from
// the Analysis tab's "How it works" button.
import { Dialog } from "frappe-ui";
import { brand } from "@/branding";
import { __ } from "@/lib/i18n";

const open = defineModel({ type: Boolean, default: false });
</script>
