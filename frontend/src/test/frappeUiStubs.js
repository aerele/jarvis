// Plain stand-ins for the frappe-ui components the draft parts use, for specs. The real barrel does
// not load under vitest. Each stand-in keeps what a spec asserts on: the words, the disabled and busy
// states, the events and the v-model. Use it as
//   vi.mock("frappe-ui", async () => await import("@/test/frappeUiStubs.js"));
import { defineComponent, h } from "vue";

export const Badge = defineComponent({
	name: "Badge",
	props: { label: String, theme: String, variant: String, size: String },
	setup(props, { slots, attrs }) {
		return () =>
			h(
				"span",
				{
					...attrs,
					class: ["fui-badge", attrs.class],
					"data-theme": props.theme,
					"data-variant": props.variant,
				},
				slots.default ? slots.default() : props.label
			);
	},
});

export const Button = defineComponent({
	name: "Button",
	props: {
		label: String,
		variant: String,
		theme: String,
		size: String,
		loading: Boolean,
		disabled: Boolean,
		iconLeft: [String, Object],
	},
	setup(props, { slots, attrs }) {
		return () =>
			h(
				"button",
				{
					type: "button",
					"data-variant": props.variant,
					"data-theme": props.theme,
					disabled: props.disabled || props.loading,
					"aria-busy": props.loading ? "true" : undefined,
					...attrs,
					class: ["fui-button", attrs.class],
				},
				slots.default ? slots.default() : props.label
			);
	},
});

export const FormControl = defineComponent({
	name: "FormControl",
	inheritAttrs: false,
	props: {
		type: { type: String, default: "text" },
		modelValue: [String, Number, Boolean],
		options: { type: Array, default: () => [] },
		label: String,
		placeholder: String,
		disabled: Boolean,
		variant: String,
		size: String,
		rows: [Number, String],
	},
	emits: ["update:modelValue"],
	setup(props, { emit, attrs }) {
		const common = () => ({
			...attrs,
			class: ["fui-control", attrs.class],
			"data-type": props.type,
			"aria-label": attrs["aria-label"] || props.label,
			disabled: props.disabled,
			placeholder: props.placeholder,
		});
		return () => {
			if (props.type === "select") {
				return h(
					"select",
					{
						...common(),
						value: props.modelValue,
						onChange: (e) => emit("update:modelValue", e.target.value),
					},
					props.options.map((o) => {
						const value = typeof o === "string" ? o : o.value;
						return h(
							"option",
							{ value },
							typeof o === "string" ? o : o.label || value
						);
					})
				);
			}
			const tag = props.type === "textarea" ? "textarea" : "input";
			return h(tag, {
				...common(),
				type: tag === "input" ? props.type : undefined,
				value: props.modelValue,
				onInput: (e) => emit("update:modelValue", e.target.value),
			});
		};
	},
});

export const DatePicker = defineComponent({
	name: "DatePicker",
	props: { modelValue: String, value: String },
	emits: ["update:modelValue", "change"],
	setup(props, { emit, attrs }) {
		return () =>
			h("input", {
				class: "fui-datepicker",
				type: "date",
				"aria-label": attrs["aria-label"],
				value: props.modelValue ?? props.value,
				onInput: (e) => {
					emit("update:modelValue", e.target.value);
					emit("change", e.target.value);
				},
			});
	},
});

export const Autocomplete = defineComponent({
	name: "Autocomplete",
	props: { modelValue: [String, Object], options: { type: Array, default: () => [] } },
	emits: ["update:modelValue", "update:query"],
	setup(props, { emit, attrs }) {
		return () =>
			h("input", {
				class: "fui-autocomplete",
				"aria-label": attrs["aria-label"],
				value:
					typeof props.modelValue === "string"
						? props.modelValue
						: props.modelValue?.value,
				onInput: (e) => {
					emit("update:modelValue", e.target.value);
					emit("update:query", e.target.value);
				},
			});
	},
});

export const FeatherIcon = defineComponent({
	name: "FeatherIcon",
	props: { name: String },
	setup(props, { attrs }) {
		return () => h("i", { ...attrs, "data-icon": props.name });
	},
});

export const Checkbox = defineComponent({
	name: "Checkbox",
	inheritAttrs: false,
	props: { modelValue: Boolean, disabled: Boolean, size: String, label: String },
	emits: ["update:modelValue"],
	setup(props, { emit, attrs }) {
		return () =>
			h("input", {
				...attrs,
				type: "checkbox",
				class: ["fui-checkbox", attrs.class],
				checked: props.modelValue,
				disabled: props.disabled,
				onChange: (e) => emit("update:modelValue", e.target.checked),
			});
	},
});

export const Progress = defineComponent({
	name: "Progress",
	props: { value: Number, size: String },
	setup(props, { attrs }) {
		return () =>
			h("div", {
				...attrs,
				role: "progressbar",
				"aria-valuenow": props.value,
				class: ["fui-progress", attrs.class],
			});
	},
});

// The menu's options are drawn flat (a spec reads them without opening anything).
export const Dropdown = defineComponent({
	name: "Dropdown",
	props: { options: { type: Array, default: () => [] } },
	setup(props, { slots }) {
		return () =>
			h("span", { class: "fui-dropdown" }, [
				slots.default ? slots.default() : null,
				...props.options.map((o) =>
					h(
						"button",
						{ type: "button", class: "fui-menuitem", onClick: o.onClick },
						o.label
					)
				),
			]);
	},
});
