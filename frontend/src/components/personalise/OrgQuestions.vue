<template>
	<section
		v-if="rows.length"
		class="flex flex-col gap-3 px-5 pt-4"
		:aria-label="__('Questions')"
	>
		<h2 class="text-base font-semibold text-ink-gray-9">
			{{ __("Questions from your organisation") }}
		</h2>
		<div
			v-for="row in rows"
			:key="row.name"
			class="flex flex-col gap-3 rounded-lg border border-outline-gray-2 p-4"
		>
			<p class="text-base text-ink-gray-9">{{ row.question }}</p>
			<FormControl
				type="textarea"
				:rows="2"
				:placeholder="__('Your answer')"
				:modelValue="drafts[row.name] || ''"
				@update:modelValue="(v) => (drafts[row.name] = v)"
			/>
			<div class="flex items-center gap-2">
				<Button
					variant="solid"
					:label="__('Answer')"
					:disabled="!(drafts[row.name] || '').trim()"
					:loading="busy === row.name"
					@click="answer(row)"
				/>
				<Button
					variant="subtle"
					:label="__('Not now')"
					:disabled="busy === row.name"
					@click="later(row)"
				/>
			</div>
		</div>
	</section>
</template>

<script setup>
// OrgQuestions - open questions an admin rule ("From your organisation") or a
// reviewer asked this user, shown above My Preferences. Renders nothing when
// there are none, so most users see only My Preferences. Answering saves a note
// (personalise_api.answer_question); "Not now" sets it aside. Both drop the
// question from this list.
import { ref, reactive, onMounted } from "vue";
import { Button, FormControl, toast } from "frappe-ui";
import { answerQuestion, ignoreQuestion, listQuestionsPage } from "@/api/personalise";
import { errHtml } from "@/lib/errors";
import { __ } from "@/lib/i18n";

const ORIGINS = "From your organisation,From your reviewer";

const rows = ref([]);
const drafts = reactive({});
const busy = ref(null);

async function reload() {
	try {
		const out = await listQuestionsPage({
			status: "Unanswered",
			origins: ORIGINS,
			sort: "oldest",
			page_length: 20,
		});
		rows.value = (out && out.rows) || [];
	} catch {
		rows.value = []; // best-effort: My Preferences still works
	}
}

function drop(row) {
	rows.value = rows.value.filter((r) => r.name !== row.name);
	delete drafts[row.name];
}

async function answer(row) {
	busy.value = row.name;
	try {
		await answerQuestion({ name: row.name, text: drafts[row.name].trim() });
		drop(row);
		toast.success(__("Answer saved"));
	} catch (e) {
		toast.error(errHtml(e));
	} finally {
		busy.value = null;
	}
}

async function later(row) {
	busy.value = row.name;
	try {
		await ignoreQuestion(row.name);
		drop(row);
	} catch (e) {
		toast.error(errHtml(e));
	} finally {
		busy.value = null;
	}
}

onMounted(reload);
defineExpose({ reload });
</script>
