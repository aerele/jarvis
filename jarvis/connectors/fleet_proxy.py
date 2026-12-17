"""MCP requests for a sign-in Fleet keeps.

When Fleet signed a user in (``registration_mode`` "fleet"), this site holds only
the name of the connection on Fleet, never a token. :func:`oauth.resolve_connector_token`
then returns a :class:`FleetCredential` instead of a bearer token, and
:class:`~jarvis.connectors.mcp_client.McpClient` sends each request through
:meth:`FleetCredential.open_request`: admin adds the token and forwards the request
to the connector's fixed MCP URL.

Admin always answers 200 and puts the vendor's status in
:data:`UPSTREAM_STATUS_HEADER`, so a vendor 401 never looks like this site's own
admin credentials being rejected. :class:`_ProxiedResponse` restores that status,
so the MCP client reads the answer exactly as if the vendor had sent it.
"""

from __future__ import annotations

from dataclasses import dataclass

from jarvis.exceptions import JarvisError

UPSTREAM_STATUS_HEADER = "X-Jarvis-Upstream-Status"
#: Fleet sets this when the connection can never work again (revoked, or deleted).
CONNECTION_GONE_HEADER = "X-Jarvis-Connection-Gone"
#: Shown when this site cannot reach Fleet. Chat and other connectors keep working.
UNREACHABLE_MESSAGE = "Jarvis Fleet, which signs this app in, is not reachable right now. Try again shortly."
BUSY_MESSAGE = "Jarvis Fleet, which signs this app in, is busy. Try again in a minute."
LINK_BROKEN_MESSAGE = (
	"This site's link to Jarvis Fleet needs attention, so this app cannot be used. Ask your admin."
)


@dataclass(frozen=True)
class FleetCredential:
	"""Stands in for a bearer token: the Fleet connection to send requests through."""

	connection: str

	def open_request(
		self,
		url: str,
		*,
		method: str = "POST",
		headers: dict | None = None,
		body: bytes | None = None,
		connect_timeout: float = 5.0,
		read_timeout: float = 20.0,
		**_unused,
	):
		"""Same contract as ``ssrf.open_pinned_request``: returns ``(response, pool, url)``.
		``url`` is ignored: Fleet sends the request only to the connector's fixed URL."""
		import requests

		from jarvis import admin_client

		try:
			resp = admin_client.oauth_gateway_mcp_proxy(
				connection=self.connection,
				http_method=method,
				headers={k: v for k, v in (headers or {}).items() if k.lower() != "authorization"},
				body=(body or b"").decode("utf-8"),
				# The caller's read_timeout is already cut to what is left of the call's
				# budget; a larger connect_timeout must not stretch it.
				timeout_s=read_timeout,
			)
		except (JarvisError, requests.RequestException) as exc:
			# A RequestException the admin client leaves unwrapped is a setup fault, such
			# as a bad admin URL or a redirect loop.
			raise _admin_failure(exc) from exc
		# Any other exception is a bug: the broker reports it as an internal error.
		proxied = _ProxiedResponse.from_admin(resp)
		if resp.headers.get(CONNECTION_GONE_HEADER):
			_forget(self.connection)
		return proxied, proxied, url


def _admin_failure(exc: Exception):
	"""The MCP error for a failed call to admin. Only an outage counts toward the
	connector's circuit breaker; a rate limit or a broken link to Fleet does not.
	A broken link is a plain ``http_error``: a ``protocol_error`` would queue a tool
	re-list that fails the same way."""
	import frappe

	from jarvis.connectors.mcp_client import ERR_HTTP, ERR_TRANSPORT, McpError
	from jarvis.exceptions import AdminRateLimitedError, AdminSiteIsCopyError, AdminUnreachableError

	if isinstance(exc, AdminRateLimitedError):
		return McpError(BUSY_MESSAGE, kind=ERR_HTTP, code=429)
	if isinstance(exc, AdminSiteIsCopyError):
		return McpError(str(exc), kind=ERR_HTTP)
	if isinstance(exc, AdminUnreachableError):
		frappe.logger("jarvis.connectors").warning("Fleet proxy unreachable", exc_info=True)
		return McpError(UNREACHABLE_MESSAGE, kind=ERR_TRANSPORT)
	# Admin refused this site's credentials or the request, or cannot be addressed at all:
	# a setup fault, not an outage.
	frappe.log_error(title="Fleet proxy call refused")
	return McpError(LINK_BROKEN_MESSAGE, kind=ERR_HTTP)


class _ProxiedResponse:
	"""The admin response with the vendor's status, read like a ``urllib3.HTTPResponse``."""

	connection = None  # nothing for the MCP client to re-arm

	def __init__(self, resp, status: int):
		self._resp = resp
		self.headers = resp.headers
		self.status = status

	@classmethod
	def from_admin(cls, resp) -> _ProxiedResponse:
		"""Admin answers 200 with the vendor's status in a header. Anything else, such
		as a login page a redirect led to, is not an answer from the vendor."""
		from jarvis.connectors.mcp_client import ERR_HTTP, McpError

		status = _upstream_status(resp)
		if resp.status_code != 200 or status is None:
			resp.close()
			raise McpError(LINK_BROKEN_MESSAGE, kind=ERR_HTTP)
		return cls(resp, status)

	def stream(self, amt: int = 8192, decode_content: bool = True):
		return self._resp.raw.stream(amt, decode_content=decode_content)

	def close(self) -> None:
		self._resp.close()


def _upstream_status(resp) -> int | None:
	try:
		status = int(resp.headers.get(UPSTREAM_STATUS_HEADER) or "")
	except ValueError:
		return None
	return status if 100 <= status <= 599 else None


def _forget(connection: str) -> None:
	"""Drop this site's copy of a connection Fleet says is gone. Never raises: the
	call still fails with the vendor-style 401 the MCP client reads.

	The delete here is part of the caller's transaction, so this request already
	sees the row gone. A background job repeats it, so a rollback of the caller
	cannot bring the row back. Nothing here commits the caller's own writes."""
	import frappe

	from jarvis.connectors import mcp_oauth_store

	if not connection:
		return
	try:
		mcp_oauth_store.forget_fleet_connection(connection)
		frappe.enqueue(
			"jarvis.connectors.mcp_oauth_store.forget_fleet_connection",
			queue="short",
			connection=connection,
		)
	except Exception:
		frappe.logger("jarvis.connectors").warning("forgetting a gone Fleet connection failed", exc_info=True)
