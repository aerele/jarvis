"""The routine step ``agent.ask``: ask ONE of the owner's agents a QUESTION and use its answer as data.

    {"step": "agent.ask", "out": "plan", "label": "Ask the stock agent",
     "params": {"agent": "<agent row name>", "question": "Stock of the items below by {{today}}+14?",
                "input_from": "lines", "output_schema": {...}}}

It is a step of kind ``agent`` beside ``agent.task``, but the agent only READS: the question is a
teamwork ask (``teamwork.open_ask``, asker: this run, for the routine's owner). The agent answers in
a one-turn chat of its own whose tools are refused unless they are pure reads, it cannot ask another
agent, and the chat and its runtime session are closed once the answer is recorded. Only an agent
that may be asked (``Can be asked by other agents`` on, no browser, shell or other native tool that
acts) and that the routine's owner owns can be asked. The run waits without holding a worker
(``waiting_agent``, ``agent_wait``) and goes on when the ask is answered, or fails in plain words after
``teamwork.EXPIRE_MINUTES``.

The answer is VALUES, never a write target: it is a taint source exactly like ``agent.task`` (no change
step may read it, only ``notify.owner`` and ``think.json``; text from outside never feeds it).

"Try it" starts no ask: the test stops at this step and shows the question it would put.
"""

from __future__ import annotations

import frappe
from frappe import _

from jarvis.agents import agent_wait, teamwork
from jarvis.agents.steps import StepContext, StepError, plain

MIN_QUESTION = 8
NOT_YOURS = "{0}you have no agent with that name. Pick one of your own agents."
OFF = "{0}{1} is switched off. Switch it on first."
DRAFT = "{0}{1} is still a draft. Take it live first, then ask it."
NOT_ASKABLE = (
	'{0}{1} does not take questions. Switch on "Can be asked by other agents" in its settings, or '
	"pick another agent."
)
NOT_TEAMMATE = (
	"{0}{1} is not one of the agents {2} may ask. Add it to the Teammates of {2} in its settings, or "
	"pick another agent."
)
CAN_ACT = (
	"{0}{1} can do more than read (it has the browser, a shell or other tools that act), so it cannot "
	"answer a routine's question. Pick another agent, or hand it a task with the Give an agent a task step."
)
ASK_AGENT = "Step {0}: which of your agents should answer this? Give its name."
ASK_QUESTION = "Step {0}: what do you want to know from the agent? Write the question in a sentence."
TOO_LONG = "Step {0} has a question that is too long. Keep it under {1} characters."


# --------------------------------------------------------------------------- #
# save checks
# --------------------------------------------------------------------------- #
def check_shape(n: int, params: dict, before: list) -> None:
	"""A question of sensible length, an output schema in full form."""
	question = params.get("question")
	if isinstance(question, str) and len(question) > teamwork.QUESTION_CAP:
		frappe.throw(_(TOO_LONG).format(n, teamwork.QUESTION_CAP))
	if params.get("output_schema"):
		from jarvis.agents import step_registry

		step_registry._check_think(n, {"output_schema": params["output_schema"]}, before)


def vague_asks(n: int, params: dict) -> list[dict]:
	"""The questions for an ask step that does not say which agent or what to ask."""
	asks = []
	agent = params.get("agent")
	if not isinstance(agent, str) or not agent.strip():
		asks.append({"step": n, "missing": "agent", "ask": _(ASK_AGENT).format(n)})
	question = params.get("question")
	if not isinstance(question, str) or len(question.strip()) < MIN_QUESTION:
		asks.append({"step": n, "missing": "question", "ask": _(ASK_QUESTION).format(n)})
	return asks


def agent_row(name):
	"""The WHOLE row: whether the agent is askable depends on its browser, shell and tool settings."""
	return frappe.db.get_value("Jarvis User Agent", name, "*", as_dict=True) if name else None


def refusal(params: dict, owner: str, prefix: str = "", asker: str | None = None) -> str | None:
	"""The plain sentence for an agent this person's routine may not ask, else None. The same words for
	a missing agent and another person's. Used at save and again at every run. ``asker`` is the agent
	the routine belongs to: it may ask only its own teammates (``teamwork.directory``), never itself,
	so a routine is no way round the Teammates setting."""
	row = agent_row(params.get("agent"))
	if not row or row.owner != owner:
		return _(NOT_YOURS).format(prefix)
	name = row.agent_name or _("The agent")
	if not frappe.utils.cint(row.enabled):
		return _(OFF).format(prefix, name)
	if frappe.utils.cint(row.is_draft):
		return _(DRAFT).format(prefix, name)
	if not frappe.utils.cint(row.can_be_asked):
		return _(NOT_ASKABLE).format(prefix, name)
	if not teamwork.native_reads_only(row):
		return _(CAN_ACT).format(prefix, name)
	if not teamwork.askable(row, owner):
		return _(NOT_ASKABLE).format(prefix, name)
	return _teammate_refusal(row, asker, owner, prefix)


def _teammate_refusal(row, asker: str | None, owner: str, prefix: str) -> str | None:
	"""A routine of an agent asks only that agent's teammates; one of the owner alone has no list."""
	if not asker:
		return None
	mine = frappe.db.get_value("Jarvis User Agent", asker, "*", as_dict=True)
	if (
		not mine
		or row.name == mine.name
		or row.name not in {e["agent"] for e in teamwork.directory(mine, owner)}
	):
		return _(NOT_TEAMMATE).format(
			prefix, row.agent_name or _("The agent"), (mine or {}).get("agent_name") or _("this agent")
		)
	return None


def check_agent(n: int, params: dict, agent: str, owner: str | None = None) -> None:
	"""At save (``owner`` is the person saving): the agent exists, is the owner's, is on, live and
	askable."""
	if not owner:
		return
	if problem := refusal(params, owner, _("Step {0}: ").format(n), agent):
		frappe.throw(problem)


def words(params: dict, source: str) -> str:
	"""The step in plain words for the save card and the routine screen."""
	name = (
		frappe.db.get_value("Jarvis User Agent", params.get("agent"), "agent_name")
		if params.get("agent")
		else None
	) or _("an agent")
	question = " ".join(str(params.get("question") or "").split())
	short = question if len(question) <= 120 else question[:117] + "..."
	data = _(" It is given {0}.").format(source) if params.get("input_from") else ""
	return _("Ask {0} a question: {1}{2} It only reads, and its answer is values only.").format(
		name, short, data
	)


# --------------------------------------------------------------------------- #
# the run
# --------------------------------------------------------------------------- #
def agent_ask(ctx: StepContext, params: dict) -> dict:
	"""Put the question, or (after the wake-up) return the answer. Raises ``AgentParked`` while the
	agent answers."""
	if problem := refusal(params, ctx.run_user, asker=ctx.agent):
		raise StepError("agent_refused", problem)
	row = agent_row(params.get("agent"))
	name = row.agent_name or _("The agent")
	question = " ".join(str(params.get("question") or "").split())[: teamwork.QUESTION_CAP]
	if ctx.test:
		# "Try it": no ask, no admission, no chat. The test stops here and shows the question.
		ctx.summary_line = plain(_("{0} would be asked: {1}. The test asked nobody.").format(name, question))
		return {"text": plain(_("Test only. {0} would be asked: {1}").format(name, question))}
	return agent_wait.run_or_wait(
		ctx,
		kind="ask",
		agent=row,
		prompt=prompt_of(ctx, params, question),
		allow_computer=False,
		question=question,
	)


def prompt_of(ctx: StepContext, params: dict, question: str) -> str:
	"""The words the answering turn starts with: teamwork's read-only ask, the data (when asked for)
	and the shape of the answer."""
	from jarvis.agents.steps import agent_task, think

	prompt = teamwork.prompt_for(ctx.title or _("A routine"), question, routine=True)
	if params.get("input_from"):
		prompt += "\n\n" + agent_task.data_block(ctx, params["input_from"])
	schema = params.get("output_schema")
	return think.with_shape(prompt, think.closed(schema)) if schema else prompt
