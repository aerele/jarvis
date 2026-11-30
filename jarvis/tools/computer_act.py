"""Click an element (``ref``), type ``text`` into one, press a ``key``, attach a file, or sign in.

``action: "upload"`` attaches one file from ``/work/uploads`` (``path``) to the file field
``ref``; the page's own file picker does not open in the computer.

``action: "login"`` (RC23) signs in on the open page with the chatting person's saved login
for the page's host: the model names only the refs of the user name and password fields
(``username_ref``, ``password_ref``) and whether to ``submit``. The login is never an
argument. With no saved login the gate parks a sign-in request card instead
(``computer.login_needs_request``) and fills ``host``, ``agent``, ``conversation`` and
``seal`` (and the display-only ``page_title``) from the session and the pool's report of
the page (``computer.login_precheck``); the model's own values for them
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
	)
