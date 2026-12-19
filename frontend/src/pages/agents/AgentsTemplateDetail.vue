<template>
	<div class="flex h-full flex-col overflow-hidden">
		<LayoutHeader>
			<template #left-header>
				<Breadcrumbs
					:items="[
						{ label: 'Agents', route: { name: 'AgentsList' } },
						{ label: 'Templates', route: { name: 'AgentsTemplates' } },
						{ label: view ? view.template_name : 'Template' },
					]"
				/>
			</template>
		</LayoutHeader>
		<div class="min-h-0 flex-1 overflow-y-auto px-6 py-7 sm:px-14">
			<div v-if="loading" class="text-sm text-ink-gray-7">Loading…</div>
			<div v-else-if="error" class="flex flex-col items-start gap-3">
				<ErrorMessage :message="error" />
				<Button
					label="Back to templates"
					@click="router.push({ name: 'AgentsTemplates' })"
				/>
			</div>
			<div v-else-if="view" class="mx-auto flex max-w-5xl flex-col gap-8 lg:flex-row">
				<div class="flex min-w-0 flex-1 flex-col gap-6" data-main>
					<div class="flex items-center gap-4">
						<AgentAvatar :avatar="avatar" size="lg" />
						<div class="min-w-0">
							<h1 class="truncate text-2xl font-semibold text-ink-gray-9">
								{{ view.template_name }}
							</h1>
							<div class="text-p-sm text-ink-gray-6" data-maker>
								{{ makerLine(view) }} · v{{ view.version }}
							</div>
						</div>
					</div>
					<p v-if="view.summary" class="text-p-base text-ink-gray-8">
						{{ view.summary }}
					</p>

					<section
						v-if="routines.length"
						data-part="routines"
						class="flex flex-col gap-2"
					>
						<h2 class="text-base font-semibold text-ink-gray-9">Routines it brings</h2>
						<div class="divide-y divide-outline-gray-1 rounded-xl bg-surface-gray-1">
							<div v-for="r in routines" :key="r.key" data-routine class="px-4 py-3">
								<div class="text-base text-ink-gray-9">{{ r.title }}</div>
								<div class="text-p-sm text-ink-gray-7">
									{{ templateRoutineWhen(r) }}
								</div>
							</div>
						</div>
						<p class="text-p-sm text-ink-gray-7">
							They arrive switched off. You switch on the ones you want.
						</p>
					</section>

					<section
						v-if="questions.length"
						data-part="questions"
						class="flex flex-col gap-2"
					>
						<h2 class="text-base font-semibold text-ink-gray-9">What it asks you</h2>
						<div class="divide-y divide-outline-gray-1 rounded-xl bg-surface-gray-1">
							<div
								v-for="q in questions"
								:key="q.key"
								data-question
								class="px-4 py-3"
							>
								<div class="text-base text-ink-gray-9">{{ q.text }}</div>
								<div v-if="hasDefault(q)" class="text-p-sm text-ink-gray-7">
									Default {{ shownDefault(q.default) }}.
								</div>
							</div>
						</div>
					</section>

					<section v-if="stacks.length" data-part="stacks" class="flex flex-col gap-2">
						<h2 class="text-base font-semibold text-ink-gray-9">Stacks it adds</h2>
						<ul class="list-disc pl-5 text-p-base text-ink-gray-8">
							<li v-for="s in stacks" :key="s.id" data-stack>
								{{ stackName(s.id) }}
							</li>
						</ul>
					</section>

					<section v-if="can.length" data-part="can" class="flex flex-col gap-2">
						<h2 class="text-base font-semibold text-ink-gray-9">What it can do</h2>
						<ul class="list-disc pl-5 text-p-base text-ink-gray-8">
							<li v-for="line in can" :key="line">{{ line }}</li>
						</ul>
					</section>
				</div>

				<aside class="w-full shrink-0 lg:sticky lg:top-0 lg:w-72 lg:self-start" data-side>
					<div class="flex flex-col gap-4 rounded-xl border border-outline-gray-1 p-4">
						<Button variant="solid" label="Use template" data-use @click="use" />
						<p class="text-p-sm text-ink-gray-7">
							Opens New agent with this template picked. You answer its questions,
							try it, then switch it on.
						</p>
						<dl class="flex flex-col gap-1 text-p-sm text-ink-gray-7">
							<div class="flex justify-between gap-2">
								<dt>Made by</dt>
								<dd class="text-ink-gray-9">{{ madeBy }}</dd>
							</div>
							<div class="flex justify-between gap-2">
								<dt>Version</dt>
								<dd class="text-ink-gray-9">v{{ view.version }}</dd>
							</div>
						</dl>
						<Button
							variant="ghost"
							label="Copy link"
							iconLeft="link"
							@click="copyLink"
						/>
					</div>
				</aside>
			</div>
		</div>

		<AgentSetupDialog
			v-if="making"
			v-model="makeOpen"
			door="page"
			:template="making"
			@created="onCreated"
		/>
	</div>
</template>

<script setup>
// /agents/templates/:id: what one template brings, and a sticky Use. Reviews and ratings are not
// shown (they are not built yet).
import { computed, onMounted, ref } from "vue";
import { useRouter } from "vue-router";
import { Breadcrumbs, Button, ErrorMessage, toast } from "frappe-ui";
import * as api from "@/api/agentsFramework";
import LayoutHeader from "@/components/LayoutHeader.vue";
import { DEFAULT_AVATAR_COLOR } from "@/lib/agentAvatar";
import { fresh } from "@/lib/agentPractice";
import { errMessage } from "@/lib/errors";
import { templateRoutineWhen } from "@/lib/agentTemplateWhen";
import { canLines } from "@/lib/templateCan";
import { makerLine, stackName } from "@/lib/templateCards";
import AgentAvatar from "./components/AgentAvatar.vue";
import AgentSetupDialog from "./components/AgentSetupDialog.vue";

const props = defineProps({ id: { type: String, required: true } });
const router = useRouter();
const view = ref(null);
const loading = ref(true);
const error = ref("");
const making = ref(null);
const makeOpen = ref(false);

const agent = computed(() => view.value?.agent || {});
const routines = computed(() => view.value?.routines || []);
const questions = computed(() => view.value?.questions || []);
const stacks = computed(() => agent.value.stacks || []);
const avatar = computed(() => ({
	shape: agent.value.avatar_shape || "circle",
	color: agent.value.avatar_color || DEFAULT_AVATAR_COLOR,
}));
const madeBy = computed(() =>
	view.value?.origin === "Aerele" ? "Jarvis team" : view.value?.by || ""
);
// A number default reads in Indian grouping, like draftFormat.money ("5,00,000").
const shownDefault = (v) =>
	v !== "" && v !== null && !Number.isNaN(Number(v)) && typeof v !== "boolean"
		? Number(v).toLocaleString("en-IN", { maximumFractionDigits: 2 })
		: v;
const hasDefault = (q) => q.default !== undefined && q.default !== null && q.default !== "";
// Plain lines from the tool set; no tool name is shown.
const can = computed(() => canLines(view.value?.tool_groups, view.value?.apps));

function use() {
	making.value = { id: view.value.template_id, name: view.value.template_name };
	makeOpen.value = true;
}
function onCreated(name) {
	fresh.name = name;
	router.push({ name: "AgentsList", query: { agent: name } });
}
async function copyLink() {
	try {
		await navigator.clipboard.writeText(window.location.href);
		toast.success("Link copied");
	} catch {
		toast.error("Could not copy the link");
	}
}

onMounted(async () => {
	try {
		view.value = await api.getTemplate(props.id);
	} catch (e) {
		error.value = errMessage(e);
	} finally {
		loading.value = false;
	}
});
</script>
