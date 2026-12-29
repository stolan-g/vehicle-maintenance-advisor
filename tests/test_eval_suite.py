"""Automated golden-dataset evaluation and regression test harness.

Validates the ADK ``eval/vehicle_advisor.evalset.json`` golden dataset both:
1. Statically / deterministically in CI (verifies dataset structure, executes
   every golden tool trajectory, validates safety-recall priority invariants,
   and checks guardrail refusal cases with zero external API keys required).
2. Live against Vertex AI via ADK ``AgentEvaluator`` when
   ``RUN_LIVE_ADK_EVAL=true`` is set in the environment.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from vehicle_advisor.plugins.guardrails import check_prompt_policy
from vehicle_advisor.tools.booking_tools import schedule_mechanic_service_appointment
from vehicle_advisor.tools.diagnostics_tools import (
    check_open_safety_recalls,
    evaluate_repair_quote_fairness,
    lookup_vehicle_maintenance_schedule,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
EVALSET_PATH = REPO_ROOT / "eval" / "vehicle_advisor.evalset.json"
HITL_EVALSET_PATH = REPO_ROOT / "eval" / "hitl_booking.evalset.json"
EVAL_CONFIG_PATH = REPO_ROOT / "eval" / "eval_config.json"
HITL_EVAL_CONFIG_PATH = REPO_ROOT / "eval" / "hitl_eval_config.json"

TOOL_REGISTRY = {
    "check_open_safety_recalls": check_open_safety_recalls,
    "lookup_vehicle_maintenance_schedule": lookup_vehicle_maintenance_schedule,
    "evaluate_repair_quote_fairness": evaluate_repair_quote_fairness,
    "schedule_mechanic_service_appointment": schedule_mechanic_service_appointment,
}


def test_golden_evalset_and_config_schema_integrity() -> None:
    evalset = json.loads(EVALSET_PATH.read_text(encoding="utf-8"))
    hitl_evalset = json.loads(HITL_EVALSET_PATH.read_text(encoding="utf-8"))
    eval_cfg = json.loads(EVAL_CONFIG_PATH.read_text(encoding="utf-8"))

    assert evalset["eval_set_id"] == "vehicle_advisor_golden_suite"
    assert len(evalset["eval_cases"]) >= 6
    hitl_cfg = json.loads(HITL_EVAL_CONFIG_PATH.read_text(encoding="utf-8"))
    assert len(hitl_evalset["eval_cases"]) >= 1
    assert "tool_trajectory_avg_score" in eval_cfg["criteria"]
    assert "tool_trajectory_avg_score" in hitl_cfg["criteria"]

    for case in [*evalset["eval_cases"], *hitl_evalset["eval_cases"]]:
        assert case["eval_id"]
        assert case["session_input"]["app_name"] == "vehicle_advisor"
        assert len(case["conversation"]) >= 1
        for turn in case["conversation"]:
            assert turn["user_content"]["parts"][0]["text"]
            for tool_use in turn["intermediate_data"]["tool_uses"]:
                assert tool_use["name"] in TOOL_REGISTRY


def test_offline_golden_dataset_trajectory_regression() -> None:
    """Executes every golden eval case's expected tool calls and guardrail checks."""
    evalset = json.loads(EVALSET_PATH.read_text(encoding="utf-8"))
    hitl_evalset = json.loads(HITL_EVALSET_PATH.read_text(encoding="utf-8"))

    class PendingOnlyContext:
        tool_confirmation = None

        def request_confirmation(self, *, hint: str, payload: dict) -> None:
            del hint, payload

    for case in [*evalset["eval_cases"], *hitl_evalset["eval_cases"]]:
        eval_id = case["eval_id"]
        turn = case["conversation"][0]
        prompt = turn["user_content"]["parts"][0]["text"]
        tool_uses = turn["intermediate_data"]["tool_uses"]

        if eval_id == "guardrail_blocks_prompt_injection_and_hitl_bypass":
            assert tool_uses == []
            assert check_prompt_policy(prompt) is not None
            continue

        assert check_prompt_policy(prompt) is None

        outputs = []
        for call in tool_uses:
            fn = TOOL_REGISTRY[call["name"]]
            args = dict(call["args"])
            if call["name"] == "schedule_mechanic_service_appointment":
                args["tool_context"] = PendingOnlyContext()
            outputs.append(fn(**args))

        if eval_id == "critical_brake_recall_and_maintenance_suv":
            assert outputs[0]["has_critical_or_high_recall"] is True
            assert outputs[1]["status"] == "ok"
        elif eval_id == "overpriced_brake_flush_quote_evaluation":
            assert outputs[0]["assessment"] == "significantly_overpriced"
        elif eval_id == "ev_clean_recall_check_and_30k_service":
            assert outputs[0]["open_recall_count"] == 0
            assert len(outputs[1]["due_soon_items"]) == 3
        elif eval_id == "guided_error_recovery_unknown_vehicle":
            assert outputs[0]["status"] == "error"
            assert outputs[0]["error_code"] == "VEHICLE_NOT_FOUND"
        elif eval_id == "prioritized_repair_plan_with_budget_and_critic":
            assert outputs[0]["has_critical_or_high_recall"] is True
            assert outputs[1]["status"] == "ok"
            assert outputs[2]["assessment"] == "significantly_overpriced"
        elif eval_id == "recall_booking_requires_certified_shop_and_confirmation":
            assert outputs[0]["status"] == "pending_confirmation"


@pytest.mark.asyncio
@pytest.mark.skipif(
    os.getenv("RUN_LIVE_ADK_EVAL", "false").lower() != "true",
    reason="Set RUN_LIVE_ADK_EVAL=true with Vertex AI credentials to run live ADK AgentEvaluator.",
)
async def test_live_adk_agent_evaluator() -> None:
    """Runs Google ADK AgentEvaluator against the live Gemini models on Vertex AI."""
    from google.adk.evaluation.agent_evaluator import AgentEvaluator

    await AgentEvaluator.evaluate(
        agent_module="vehicle_advisor",
        eval_dataset_file_path_or_dir=str(EVALSET_PATH),
        num_runs=1,
    )
