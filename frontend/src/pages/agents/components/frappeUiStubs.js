// Shared frappe-ui doubles for the agents specs. Use as:
//   vi.mock("frappe-ui", async () => (await import("./frappeUiStubs.js")).stubs);
export const toast = { success: () => {}, error: () => {}, warning: () => {} };
// confirmDialog records its options so a spec can press Confirm: confirmCalls.at(-1).onConfirm(...)
export const confirmCalls = [];
const confirmDialog = (options) => confirmCalls.push(options);

export const stubs = {
	toast,
	confirmDialog,
	dayjs: () => ({ format: () => "" }),
	dayjsLocal: (d) => ({ fromNow: () => "5 minutes ago", format: () => String(d) }),
	FeatherIcon: { template: "<i />" },
	LoadingIndicator: { template: "<span class='loading-indicator' />" },
	ErrorMessage: {
		props: ["message"],
		template: `<p v-if="message" class="err">{{ message }}</p>`,
	},
	Breadcrumbs: { template: "<nav />" },
	Badge: {
		props: ["label", "theme"],
		template: `<span class="badge" :data-theme="theme">{{ label }}<slot /></span>`,
	},
	Button: {
		props: ["label", "disabled", "loading", "icon", "variant"],
		emits: ["click"],
		template: `<button :disabled="disabled" :data-label="label" :data-icon="icon" @click="$emit('click')">{{ label }}<slot /><slot name="prefix" /></button>`,
	},
	Tooltip: {
		props: ["text"],
		template: `<span class="tooltip" :data-text="text"><slot /></span>`,
	},
	Switch: {
		props: ["modelValue", "disabled", "label", "description"],
		emits: ["update:modelValue"],
		template: `<div class="switch-row"><span v-if="label" class="switch-label">{{ label }}</span><span v-if="description" class="switch-help">{{ description }}</span><input class="toggle" type="checkbox" :aria-label="label" :checked="modelValue" :disabled="disabled" @change="$emit('update:modelValue', $event.target.checked)" /></div>`,
	},
	// Mirrors Tabs.vue (frappe-ui): `tabs` [{label}], the model is the INDEX, the `tab-item` slot
	// renders each trigger ({tab, selected}) and only the selected `tab-panel` is in the DOM.
	Tabs: {
		props: ["tabs", "modelValue"],
		emits: ["update:modelValue"],
		template: `<div class="tabs"><div role="tablist"><span v-for="(t, i) in tabs" :key="i" role="tab" :aria-selected="modelValue === i ? 'true' : 'false'" @click="$emit('update:modelValue', i)"><slot name="tab-item" :tab="t" :selected="modelValue === i">{{ t.label }}</slot></span></div><div class="tab-content"><slot name="tab-panel" :tab="tabs[modelValue]" /></div></div>`,
	},
	// Mirrors TabButtons.vue: `buttons` [{label, value}], the model is the value.
	TabButtons: {
		props: ["buttons", "modelValue"],
		emits: ["update:modelValue"],
		template: `<div class="tab-buttons"><button v-for="b in buttons" :key="b.value" :data-tab="b.value" :aria-pressed="modelValue === b.value ? 'true' : 'false'" @click="$emit('update:modelValue', b.value)">{{ b.label }}</button></div>`,
	},
	Checkbox: {
		props: ["modelValue", "disabled", "label"],
		emits: ["update:modelValue"],
		template: `<label><input class="check" type="checkbox" :checked="modelValue" :disabled="disabled" @change="$emit('update:modelValue', $event.target.checked)" />{{ label }}</label>`,
	},
	Select: {
		props: ["modelValue", "options", "label", "disabled"],
		emits: ["update:modelValue"],
		template: `<select class="select" :data-label="label" :value="modelValue" :disabled="disabled" @change="$emit('update:modelValue', $event.target.value)"><option v-for="o in options" :key="o.value" :value="o.value">{{ o.label }}</option></select>`,
	},
	// Mirrors TextInput.vue: one <input>, the model is a string.
	TextInput: {
		props: ["modelValue", "type", "placeholder", "disabled"],
		emits: ["update:modelValue"],
		template: `<input class="text-input" :type="type || 'text'" :value="modelValue" :placeholder="placeholder" :disabled="disabled" @input="$emit('update:modelValue', $event.target.value)" />`,
	},
	FormControl: {
		props: ["modelValue", "type", "label", "options", "disabled", "placeholder"],
		emits: ["update:modelValue"],
		template: `<select v-if="type === 'select'" class="fc" :data-label="label" :value="modelValue" @change="$emit('update:modelValue', $event.target.value)"><option v-for="o in options" :key="o.value" :value="o.value">{{ o.label }}</option></select><textarea v-else-if="type === 'textarea'" class="fc" :data-label="label" :value="modelValue" :disabled="disabled" @input="$emit('update:modelValue', $event.target.value)" /><input v-else class="fc" :type="type" :data-label="label" :value="modelValue" :disabled="disabled" @input="$emit('update:modelValue', $event.target.value)" />`,
	},
	// Mirrors Password.vue (0.1.278): a password input with an eye that shows the text.
	Password: {
		props: ["modelValue", "label", "disabled"],
		emits: ["update:modelValue"],
		data: () => ({ show: false }),
		template: `<span><input class="fc" :type="show ? 'text' : 'password'" :data-label="label" :value="modelValue" :disabled="disabled" @input="$emit('update:modelValue', $event.target.value)" /><button type="button" class="pw-eye" @click="show = !show" /></span>`,
	},
	Autocomplete: {
		props: ["options", "modelValue", "placeholder"],
		emits: ["update:modelValue", "update:query"],
		template: `<div class="autocomplete" :data-placeholder="placeholder"><button v-for="o in options" :key="o.value" class="opt" @click="$emit('update:modelValue', o)">{{ o.label }}</button></div>`,
	},
	// Mirrors Combobox.vue (0.1.278), input mode: the input is the field, `update:query` carries
	// what is typed, the model is the option's string value.
	Combobox: {
		props: ["options", "modelValue", "placeholder"],
		emits: ["update:modelValue", "update:query"],
		template: `<div class="combobox" :data-placeholder="placeholder"><input class="combobox-input" :value="modelValue" @input="$emit('update:query', $event.target.value)" /><button v-for="o in options" :key="o.value" class="opt" @click="$emit('update:modelValue', o.value)">{{ o.label }}</button></div>`,
	},
	// Mirrors node_modules/frappe-ui/src/components/Dialog/Dialog.vue (0.1.278): the ONLY
	// slots are body > body-main > body-header (title) + body-content, and `actions`
	// (shown inside the dialog, given {close}). Any other slot name renders nothing,
	// so a spec that presses a button in a wrong slot fails, as it does in the browser.
	Dialog: {
		props: ["modelValue", "options"],
		emits: ["update:modelValue", "after-leave"],
		methods: {
			close() {
				this.$emit("update:modelValue", false);
			},
		},
		template: `<div v-if="modelValue" class="dialog"><slot name="body"><slot name="body-main"><slot name="body-header"><h2><slot name="body-title">{{ (options && options.title) || 'Untitled' }}</slot></h2></slot><slot name="body-content" /></slot><div v-if="$slots.actions" class="dialog-actions"><slot name="actions" :close="close" /></div></slot></div>`,
	},
	// Mirrors Dropdown.vue (0.1.278): the trigger is the `trigger` or default slot, the menu opens
	// on click and lists `options` (flat, or groups with `items`); an option runs its `onClick`.
	Dropdown: {
		props: ["options"],
		data: () => ({ open: false }),
		computed: {
			flat() {
				return (this.options || []).flatMap((o) => (o.items ? o.items : [o]));
			},
		},
		methods: {
			pick(o) {
				this.open = false;
				if (o.onClick) o.onClick();
			},
		},
		template: `<div class="dropdown"><span class="dropdown-trigger" @click="open = !open"><slot name="trigger" :open="open"><slot :open="open" /></slot></span><div v-if="open" class="dropdown-menu"><button v-for="o in flat" :key="o.label" class="dropdown-item" :data-option="o.label" @click="pick(o)">{{ o.label }}</button></div></div>`,
	},
	ListView: {
		props: ["columns", "rows", "options"],
		template: `<div class="list"><slot /><div v-for="row in rows" :key="row.name" class="row" :data-name="row.name" @click="options && options.onRowClick && options.onRowClick(row)"><div v-for="c in columns" :key="c.key" :class="'cell-' + c.key"><slot name="cell" :column="c" :row="row" :item="row[c.key]" /></div></div></div>`,
	},
	ListHeader: { template: "<div><slot /></div>" },
	ListHeaderItem: { template: "<div />" },
	ListRows: { template: '<span class="list-rows" />' },
	ListRowItem: { template: "<div />" },
};
