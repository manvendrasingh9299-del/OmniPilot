"""The perception -> reasoning -> action -> verification loop.

Each iteration: observe the screen, ask the model for ONE step, run that step through the normal
orchestrator (validator, approvals, audit log, emergency stop), then verify the outcome and tell
the model what happened. The model never gets a shortcut around the safety layer:

* its reply must parse into a known, strictly validated action;
* the label used to judge a coordinate click is found by the agent on the observed screen,
  never taken from the model;
* a coordinate click is skipped if the screen changed since it was observed;
* an action a human denied cannot be retried;
* runs are bounded in steps, consecutive failures and model calls, and stop on repeated no-ops.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from core.actions import Action, ActionType
from core.blocking import call_blocking
from core.decision_engine import DecisionEngine
from core.errors import DecisionError, EmergencyStopError, LLMError
from core.planner import Plan, Planner
from core.task_manager import Step, Task, TaskStatus
from intelligence.llm_client import LLMClient
from intelligence.reasoning import ClickElement, Decision, HistoryEntry, build_observation_text
from intelligence.vision_model import encode_screenshot
from perception.elements import ScreenAnalysis, rect_area, rect_contains_point
from perception.waiting import screens_differ
from security.redaction import redact_text

if TYPE_CHECKING:
    from core.bootstrap import System

log = logging.getLogger(__name__)

COORDINATE_CLICKS = {ActionType.CLICK, ActionType.DOUBLE_CLICK, ActionType.RIGHT_CLICK, ActionType.DRAG}
NO_SETTLE = {ActionType.WAIT, ActionType.WAIT_FOR_TEXT, ActionType.WAIT_UNTIL_STABLE}
STUCK_REPEATS = 3


@dataclass
class AgentStep:
    """One executed (or refused) step, for display and logs."""

    index: int
    thought: str
    action: str
    outcome: str          # ok | failed | denied | blocked | skipped
    detail: str = ""
    expectation: bool | None = None
    task_id: str | None = None


@dataclass
class AgentResult:
    status: str           # done | failed | needs_input | stopped | limit | stuck
    message: str
    steps: list[AgentStep] = field(default_factory=list)
    llm_calls: int = 0
    plan: Plan | None = None
    duration_ms: float = 0.0
    run_id: str = ""

    @property
    def ok(self) -> bool:
        return self.status == "done"


def _describe(action: Action) -> str:
    params = {k: v for k, v in action.loggable().items() if k not in {"type", "description"}}
    return f"{action.type.value} {json.dumps(params, ensure_ascii=False)}" if params else action.type.value


def _signature(action: Action) -> str:
    return json.dumps({"t": action.type.value, "p": dict(action.params)}, sort_keys=True, ensure_ascii=False)


class Agent:
    """Runs a goal to completion (or to a bounded, explained stop)."""

    def __init__(self, system: "System", engine: DecisionEngine, planner: Planner, settle_seconds: float = 0.4) -> None:
        self.system = system
        self.engine = engine
        self.planner = planner
        self.settle = settle_seconds

    # ------------------------------------------------------------------ main loop
    async def run(self, goal: str) -> AgentResult:
        system, cfg = self.system, self.system.settings
        run_id = uuid.uuid4().hex[:8]
        started = time.perf_counter()
        steps: list[AgentStep] = []
        history: list[HistoryEntry] = []
        plan: Plan | None = None
        llm_calls = 0
        denied: set[str] = set()
        recent: list[tuple[str, bool]] = []
        failures = 0

        def finish(status: str, message: str) -> AgentResult:
            duration = (time.perf_counter() - started) * 1000
            system.audit.record("agent_finished", run_id=run_id, status=status, steps=len(steps),
                                llm_calls=llm_calls, duration_ms=round(duration, 1), message=message[:300])
            return AgentResult(status, message, steps, llm_calls, plan, duration, run_id)

        system.audit.record("agent_started", run_id=run_id, goal=goal, provider=self.engine.client.provider,
                            model=self.engine.client.model, max_steps=cfg.agent_max_steps)
        try:
            system.stop.check()
            analysis = await self._analyze()
            window = await call_blocking(system.controller.windows.active_window, stop=system.stop)
            plan, calls = await call_blocking(
                self.planner.plan, goal, build_observation_text(analysis, window, cfg.agent_max_elements),
                stop=system.stop)
            llm_calls += calls
            system.audit.record("agent_plan", run_id=run_id, subtasks=[s.description for s in plan.subtasks])

            for n in range(1, cfg.agent_max_steps + 1):
                system.stop.check()
                if llm_calls >= cfg.agent_max_llm_calls:
                    return finish("limit", f"Stopped: reached the limit of {cfg.agent_max_llm_calls} model calls")
                window = await call_blocking(system.controller.windows.active_window, stop=system.stop)
                observation = build_observation_text(analysis, window, cfg.agent_max_elements)
                image = None
                if cfg.llm_use_vision:
                    image = await asyncio.to_thread(encode_screenshot, analysis.screenshot.image)
                decision, calls = await call_blocking(
                    self.engine.decide, goal, plan, history, observation, image, stop=system.stop)
                llm_calls += calls
                if decision.subtask is not None:
                    plan.advance_to(decision.subtask)
                system.audit.record(
                    "agent_decision", run_id=run_id, step=n, status=decision.status,
                    thought=redact_text(decision.thought)[:300],
                    action=(decision.action.loggable() if isinstance(decision.action, Action)
                            else (vars(decision.action) if decision.action else None)),
                )
                if decision.status == "done":
                    plan.complete_all()
                    return finish("done", decision.message or "Done.")
                if decision.status == "failed":
                    return finish("failed", decision.message)
                if decision.status == "ask_user":
                    return finish("needs_input", decision.message)

                step, entry, analysis, sig, screen_changed = await self._act(run_id, n, decision, analysis, denied)
                steps.append(step)
                history.append(entry)
                system.audit.record("agent_step", run_id=run_id, step=n, outcome=step.outcome,
                                    action=step.action, detail=step.detail[:200], task_id=step.task_id)

                failures = 0 if step.outcome == "ok" else failures + 1
                if failures >= cfg.agent_max_failures:
                    return finish("failed", f"Gave up after {failures} consecutive failed actions; last: "
                                            f"{step.action} -> {step.outcome} {step.detail}")
                if step.outcome == "ok":
                    recent.append((sig, bool(screen_changed)))
                    tail = recent[-STUCK_REPEATS:]
                    if len(tail) == STUCK_REPEATS and len({s for s, _ in tail}) == 1 and not any(c for _, c in tail):
                        return finish("stuck", f"Stopped: repeated {step.action} {STUCK_REPEATS} times "
                                               "and the screen never changed")
            return finish("limit", f"Stopped after {cfg.agent_max_steps} steps without finishing")
        except EmergencyStopError as exc:
            return finish("stopped", str(exc))
        except (LLMError, DecisionError) as exc:
            return finish("failed", f"Language model problem: {exc}")
        except Exception as exc:  # noqa: BLE001 - always end with an explained result
            log.exception("Agent run %s crashed", run_id)
            return finish("failed", f"{type(exc).__name__}: {exc}")

    # ------------------------------------------------------------------ one step
    async def _act(
        self, run_id: str, n: int, decision: Decision, analysis: ScreenAnalysis, denied: set[str],
    ) -> tuple[AgentStep, HistoryEntry, ScreenAnalysis, str, bool | None]:
        system = self.system
        converted = self._to_action(decision, analysis)
        if isinstance(converted, str):               # could not even form an action
            step = AgentStep(n, decision.thought, str(decision.action), "failed", converted)
            return step, HistoryEntry(n, str(decision.action), "failed", converted), analysis, "", None

        action = converted
        sig, summary = _signature(action), _describe(action)
        outcome, detail, task_id = "ok", "", None
        if sig in denied:
            outcome, detail = "denied", "this exact action was already denied; choose a different approach"
        elif action.type in COORDINATE_CLICKS and await call_blocking(self._screen_changed, analysis, stop=system.stop):
            outcome, detail = "skipped", "the screen changed after it was observed; look at the new screen first"
        else:
            task = Task(goal=f"agent {run_id} step {n}", steps=[Step(action)])
            await system.orchestrator.run_task(task)
            task_id = task.id
            if task.status is TaskStatus.STOPPED:
                raise EmergencyStopError(task.error or "emergency stop")
            if task.status is not TaskStatus.COMPLETED:
                error = task.error or "unknown error"
                detail = error.split(": ", 1)[-1][:200]
                if error.startswith("ApprovalDeniedError"):
                    outcome, detail = "denied", "a human denied this action"
                    denied.add(sig)
                elif error.startswith("PermissionDeniedError"):
                    outcome = "blocked"
                    denied.add(sig)
                else:
                    outcome = "failed"

        if outcome == "ok" and action.type not in NO_SETTLE:
            await call_blocking(self._settle, stop=system.stop)
        new_analysis = await self._analyze()
        changed = screens_differ(analysis.screenshot.image, new_analysis.screenshot.image)
        met = None
        if decision.expect and outcome == "ok":
            matches = await call_blocking(
                system.analyzer.find_text, decision.expect.text, False, None, new_analysis, stop=system.stop)
            met = bool(matches) != decision.expect.gone
        step = AgentStep(n, decision.thought, summary, outcome, detail, met, task_id)
        entry = HistoryEntry(n, summary, outcome, detail, met, changed)
        return step, entry, new_analysis, sig, changed

    # ------------------------------------------------------------------ helpers
    def _to_action(self, decision: Decision, analysis: ScreenAnalysis) -> Action | str:
        """Concrete action for the model's choice, or a message saying why there is none.

        Safety: for clicks, the *agent* looks up what is on the observed screen at the click point
        and attaches that label, so the validator can require approval for Buy/Pay/Delete-style
        targets whatever the model claims.
        """
        chosen = decision.action
        description = ("agent: " + decision.thought)[:200]
        if isinstance(chosen, ClickElement):
            element = next((e for e in analysis.elements if e.id == chosen.id), None)
            if element is None:
                return f"There is no element {chosen.id!r} on the current screen"
            if element.enabled is False:
                return f"Element {chosen.id} is disabled"
            x, y = element.center
            params: dict = {"x": x, "y": y, "button": chosen.button}
            if element.label:
                params["label"] = element.label[:200]
            return Action(ActionType.CLICK, params, description=description)
        assert isinstance(chosen, Action)
        params = dict(chosen.params)
        if chosen.type in {ActionType.CLICK, ActionType.DOUBLE_CLICK, ActionType.RIGHT_CLICK}:
            label = self._label_at(analysis, params["x"], params["y"])
            if label:
                params["label"] = label[:200]
        return Action(chosen.type, params, description=description, risk=chosen.risk)

    @staticmethod
    def _label_at(analysis: ScreenAnalysis, x: int, y: int) -> str:
        under = [e for e in analysis.elements
                 if e.kind not in {"panel", "window"} and rect_contains_point(e.bbox, x, y)]
        return min(under, key=lambda e: rect_area(e.bbox)).label if under else ""

    def _screen_changed(self, observed: ScreenAnalysis) -> bool:
        now = self.system.screenshots.capture(self.system.settings.display_index)
        return screens_differ(observed.screenshot.image, now.image)

    def _settle(self) -> None:
        try:
            self.system.analyzer.wait_until_stable(self.settle, 3.0, 0.15)
        except EmergencyStopError:
            raise
        except Exception as exc:  # noqa: BLE001 - settling is best effort
            log.debug("settle skipped: %s", exc)

    async def _analyze(self) -> ScreenAnalysis:
        return await call_blocking(self.system.analyzer.analyze, stop=self.system.stop)


def build_agent(system: "System", client: LLMClient, settle_seconds: float = 0.4) -> Agent:
    """Wire an agent around an already built system and model client."""
    return Agent(system, DecisionEngine(client), Planner(client), settle_seconds)
