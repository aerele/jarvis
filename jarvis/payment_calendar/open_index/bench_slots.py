"""Shared Redis leases for large index rebuilds and DuckDB builds."""

from contextlib import contextmanager
from dataclasses import dataclass
from hashlib import sha256
from threading import Event, Thread

import frappe
from redis.exceptions import RedisError

from jarvis.payment_calendar import redis_slots
from jarvis.payment_calendar.open_index import constants

_SLOT_PREFIX = "jarvis:pcal2:bench_build:"
_RENEW_EVERY_S = 60


class SlotLost(Exception):
	"""The build no longer holds a bench slot."""


@dataclass(frozen=True)
class Slot:
	key: str
	token: str

	def renew(self) -> bool:
		return redis_slots.renew(self.key, self.token, constants.BENCH_SLOT_TTL_S)

	def release(self) -> None:
		redis_slots.release(self.key, self.token)

	@contextmanager
	def keep_alive(self):
		"""Renew during a blocking step. The caller checks ownership before it commits progress."""
		done, lost = Event(), Event()

		def refresh():
			# The key is shared and the token is resolved on the job thread.
			while not done.wait(_RENEW_EVERY_S):
				if not self.renew():
					lost.set()
					return

		def check(*, renew=True):
			if lost.is_set() or (renew and not self.renew()):
				raise SlotLost

		worker = Thread(target=refresh, daemon=True)
		worker.start()
		try:
			yield check
		finally:
			done.set()
			worker.join(timeout=1)


def claim(company: str, kind: str) -> Slot | None:
	"""Keep the owner's slot if it exists. Otherwise claim the first free slot."""
	slots = _slots(company, kind)
	try:
		for slot in slots:
			owner = frappe.cache.execute_command("GET", slot.key)
			if owner in (slot.token, slot.token.encode()):
				return slot if slot.renew() else None
		for slot in slots:
			if redis_slots.claim(slot.key, slot.token, constants.BENCH_SLOT_TTL_S) or slot.renew():
				return slot
	except RedisError:
		pass  # No confirmed lease means no admission.
	return None


def renew(company: str, kind: str) -> bool:
	return any(slot.renew() for slot in _slots(company, kind))


def release(company: str, kind: str) -> None:
	for slot in _slots(company, kind):
		slot.release()


def available() -> bool:
	try:
		return any(not frappe.cache.execute_command("EXISTS", key) for key in _keys())
	except RedisError:
		return False


def _slots(company: str, kind: str) -> list[Slot]:
	owner = "\0".join((frappe.local.site, company, kind))
	token = sha256(owner.encode()).hexdigest()
	return [Slot(key, token) for key in _keys()]


def _keys():
	return (
		frappe.cache.make_key(f"{_SLOT_PREFIX}{index}", shared=True)
		for index in range(constants.BENCH_BUILD_SLOTS)
	)
