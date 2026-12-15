<template>
	<Dialog
		:modelValue="modelValue"
		:options="{ title: title || (host ? `Sign in to ${host}` : 'Add a login'), size: 'sm' }"
		@update:modelValue="(v) => emit('update:modelValue', v)"
	>
		<template #body-content>
			<form class="flex flex-col gap-3" autocomplete="off" @submit.prevent="submit">
				<div v-if="origin" class="flex flex-col gap-1" data-site-check>
					<span
						class="break-all font-mono text-base font-semibold text-ink-gray-9"
						data-origin
						>{{ origin }}</span
					>
					<span class="text-p-sm text-ink-gray-6"
						>Check that this is the site you expect.</span
					>
					<span v-if="pageTitle" class="text-p-xs text-ink-gray-5" data-page-title
						>Page title: {{ pageTitle }}</span
					>
				</div>
				<FormControl
					v-if="!host"
					type="text"
					label="Site"
					placeholder="example.com"
					autocomplete="off"
					:modelValue="site"
					@update:modelValue="(v) => (site = v)"
				/>
				<FormControl
					type="text"
					label="User name"
					autocomplete="off"
					:disabled="!!presetUsername"
					:modelValue="username"
					@update:modelValue="(v) => (username = v)"
				/>
				<FormControl
					type="password"
					label="Password"
					autocomplete="new-password"
					:modelValue="password"
					@update:modelValue="(v) => (password = v)"
				/>
				<FormControl
					type="text"
					label="Label (optional)"
					autocomplete="off"
					:modelValue="label"
					@update:modelValue="(v) => (label = v)"
				/>
				<p class="text-p-sm text-ink-gray-5">
					Your password is saved in your private vault, not in the chat.
				</p>
				<ErrorMessage :message="error" />
			</form>
		</template>
		<template #actions>
			<div class="flex justify-end gap-2">
				<Button label="Cancel" @click="emit('update:modelValue', false)" />
				<Button
					variant="solid"
					:label="card ? 'Save and sign in' : 'Save'"
					:loading="saving"
					@click="submit"
				/>
			</div>
		</template>
	</Dialog>
</template>

<script setup>
// One sign-in form for a site: from the thread's sign-in card (the site is fixed) and from the
// saved logins list (the person types the site). The password lives in this field only while
// the person types. Submit hands it to save_site_login, and nothing else, and the field is
// emptied at once (also on an error: the user name stays, the password is typed again). It is
// never logged, never kept in the browser's storage, never sent anywhere else. "new-password"
// keeps the browser from filling in the person's own saved password for this site ("off" is
// ignored on password fields).
import { ref, watch } from "vue";
import { Button, Dialog, ErrorMessage, FormControl, toast } from "frappe-ui";
import * as api from "@/api/agentsFramework";
import { errMessage } from "@/lib/errors";

const props = defineProps({
	modelValue: { type: Boolean, default: false },
	// the site of the sign-in card; empty = the person types it
	host: { type: String, default: "" },
	// the token of the sign-in card this answers, and the chat it is in
	card: { type: String, default: "" },
	conversation: { type: String, default: "" },
	// the full address of the site as the card reports it, and the page's own title (text only)
	origin: { type: String, default: "" },
	pageTitle: { type: String, default: "" },
	// Replace: the saved login's user name (fixed: a new one would make a second login) and label
	presetUsername: { type: String, default: "" },
	presetLabel: { type: String, default: "" },
	title: { type: String, default: "" },
	// the agent (name) a login saved from its Logins tab is allowed for; a card carries its own
	agent: { type: String, default: "" },
});
const emit = defineEmits(["update:modelValue", "saved"]);

const site = ref("");
const username = ref("");
const password = ref("");
const label = ref("");
const saving = ref(false);
const error = ref("");

watch(
	() => props.modelValue,
	() => {
		// every open and every close starts clean (a Replace starts from the saved names)
		site.value = "";
		username.value = props.presetUsername;
		password.value = "";
		label.value = props.presetLabel;
		error.value = "";
		saving.value = false;
	},
	{ immediate: true }
);

async function submit() {
	const where = (props.host || site.value).trim();
	if (!where || !username.value.trim() || !password.value) {
		error.value = props.host
			? "Enter your user name and password."
			: "Enter the site, your user name and password.";
		return;
	}
	const secret = password.value;
	password.value = "";
	error.value = "";
	saving.value = true;
	try {
		const res = await api.saveSiteLogin({
			host: where,
			username: username.value.trim(),
			password: secret,
			label: label.value.trim(),
			card: props.card,
			conversation: props.conversation,
			...(props.card ? {} : { agent: props.agent }),
		});
		toast.success(res && res.continued ? "Saved. The agent is signing in." : "Saved.");
		emit("saved", res);
		emit("update:modelValue", false);
	} catch (e) {
		error.value = errMessage(e);
	} finally {
		saving.value = false;
	}
}
</script>
