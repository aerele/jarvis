"""Click an element (``ref``), type ``text`` into one, press a ``key``, attach a file, or sign in.

``action: "upload"`` attaches one file from ``/work/uploads`` (``path``) to the file field
``ref``; the page's own file picker does not open in the computer.

``action: "pay"`` is the final pay or place-order click: ``ref`` (the button), ``amount`` (as the page
shows it) and ``what`` (one short line). It clicks nothing: the gate parks an "Approve payment" card
(``computer.pay_precheck``) and the person's own Pay answer in the app makes the click
(``computer.pay_confirmed``).

``action: "login"`` (RC23) signs in on the open page with the chatting person's saved login
for the page's host: the model names only the refs of the user name and password fields
(``username_ref``, ``password_ref``) and whether to ``submit``. The login is never an
argument. With no saved login the gate parks a sign-in request card instead
(``computer.login_needs_request``) and fills ``host``, ``agent``, ``conversation`` and
``seal`` (and ``kind``, ``login_name`` and the display-only ``page_title``) from the session and
the pool's report of the page (``computer.login_precheck``); a saved login the agent may use
still asks the person first (a consent card), unless they ticked "Do not ask again"; the
model's own values for them
are only ever checked against the seal. The plugin declares ``action``, ``ref``, ``text``,
``key``, ``username_ref``, ``password_ref`` and ``submit`` only (``path`` joins them for
``upload``)."""

from jarvis.agents import computer


def computer_act(
	action: str,
	ref: str | None = None,
	text: str | None = None,
	key: str | None = None,
	username_ref: str | None = None,
	password_ref: str | None = None,
	submit: bool | None = None,
	host: str | None = None,
	agent: str | None = None,
	conversation: str | None = None,
	seal: str | None = None,
	page_title: str | None = None,
	path: str | None = None,
	kind: str | None = None,
	login_name: str | None = None,
	card_id: str | None = None,
	lease: str | None = None,
	parked_at: int | None = None,
	amount: str | None = None,
	what: str | None = None,
	page_url: str | None = None,
	target: str | None = None,
) -> dict:
	return computer.act(
		action,
		ref=ref,
		text=text,
		key=key,
		username_ref=username_ref,
		password_ref=password_ref,
		submit=submit,
		host=host,
		agent=agent,
		conversation=conversation,
		seal=seal,
		page_title=page_title,
		path=path,
		kind=kind,
		login_name=login_name,
		card_id=card_id,
		lease=lease,
		parked_at=parked_at,
		amount=amount,
		what=what,
		page_url=page_url,
		target=target,
	)
