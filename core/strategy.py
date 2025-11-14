# core/strategy.py → Planning Wrapper
# Role: Allows customization of agent strategy: reactive, multi-shot, confidence-based, etc.

# Responsibilities:

# Wraps around decision.generate_plan()

# Adds planning context: past failures, retries, agent profile

# Can implement logic like: “retry with different tool”, “skip if tool fails twice”, etc.

# Dependencies:

# modules/decision.py

# core/context.py (for prior steps)

# config/profiles.yaml (agent behavior/personality traits)

# Inputs: Perception + retrieved memory + prior steps

# Outputs: Structured plan: FUNCTION_CALL or FINAL_ANSWER

# core/strategy.py

from modules.perception import PerceptionResult
from modules.memory import MemoryItem
from modules.tools import summarize_tools, filter_tools_by_hint
from modules.decision import generate_plan
from core.context import AgentContext
from typing import Any


async def decide_next_action(
    context: AgentContext,
    perception: PerceptionResult,
    memory_items: list[MemoryItem],
    all_tools: list[Any],
    last_result: str = "",
) -> str:
    """
    Decides what to do next using the planning strategy defined in agent profile.
    Wraps around the `generate_plan()` logic with strategy-aware control.
    """

    strategy = context.agent_profile.strategy
    step = context.step + 1
    max_steps = context.agent_profile.max_steps
    tool_hint = perception.tool_hint

    # Check memory for workflow state
    memory_texts = [m.text for m in memory_items]
    has_f1_data = any("get_f1_standings" in m for m in memory_texts)
    has_sheet = any("create_f1_sheet" in m or "docs.google.com/spreadsheets" in m for m in memory_texts)

    # Workflow validation: If we have F1 data but no sheet, and intent involves email+sheet
    intent_lower = (perception.intent or "").lower()
    if has_f1_data and not has_sheet:
        if ("email" in intent_lower or "send" in intent_lower) and ("sheet" in intent_lower or "google" in intent_lower or "f1" in intent_lower):
            return "FUNCTION_CALL: create_f1_sheet"

    # Step 1: Try hint-based filtered tools first
    filtered_tools = filter_tools_by_hint(all_tools, hint=tool_hint)
    filtered_summary = summarize_tools(filtered_tools)

    plan = await generate_plan(
        perception=perception,
        memory_items=memory_items,
        tool_descriptions=filtered_summary,
        step_num=step,
        max_steps=max_steps,
    )

    # Validate the plan before executing
    if "send_gmail" in plan and not has_sheet and has_f1_data:
        print("[strategy] ⚠️ Workflow violation detected: Attempting to email without creating sheet first")
        return "FUNCTION_CALL: create_f1_sheet"

    # Strategy enforcement
    if strategy == "conservative":
        return plan

    if strategy == "retry_once" and "unknown" in plan.lower():
        # Retry with all tools if hint-based filtering failed
        full_summary = summarize_tools(all_tools)
        return await generate_plan(
            perception=perception,
            memory_items=memory_items,
            tool_descriptions=full_summary,
            step_num=step,
            max_steps=max_steps,
        )

    # Placeholder for future "explore_all" parallel planner
    return plan
