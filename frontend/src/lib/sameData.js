// A background read must not redraw what did not change: assign a fresh answer to a ref only
// when it differs from what the ref holds. Answers are plain JSON, so a text compare is enough.
export function setIfChanged(target, fresh) {
	if (JSON.stringify(target.value) !== JSON.stringify(fresh)) target.value = fresh;
}
