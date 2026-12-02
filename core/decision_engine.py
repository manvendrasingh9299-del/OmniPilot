"""Chooses the next step: observation + history + plan -> validated :class:`Decision`."""

from __future__ import annotations

from core.planner import Plan
from intelligence.llm_client import LLMClient
from intelligence.reasoning import (
    SYSTEM_PROMPT, Decision, HistoryEntry, ask_with_repair, build_user_prompt, parse_decision,
)


class DecisionEngine:
    """One model call per step (two if the first reply is invalid and must be repaired)."""

    def __init__(self, client: LLMClient, max_repairs: int = 1) -> None:
        self.client = client
        self.max_repairs = max_repairs

    def decide(
        self, goal: str, plan: Plan | None, history: list[HistoryEntry], observation: str,
        image: tuple[str, str] | None = None,
    ) -> tuple[Decision, int]:
        """Returns the decision and the number of model calls used."""
        prompt = build_user_prompt(goal, plan.render() if plan else "", history, observation)
        return ask_with_repair(self.client, SYSTEM_PROMPT, prompt, parse_decision,
                               self.max_repairs, (image,) if image else ())
