from typing import List, Optional
from pydantic import BaseModel
import os
import re
import json
from dotenv import load_dotenv
from modules.model_manager import ModelManager
from modules.tools import summarize_tools

model = ModelManager()
tool_context = summarize_tools(model.get_all_tools()) if hasattr(model, "get_all_tools") else ""


class PerceptionResult(BaseModel):
    user_input: str
    intent: Optional[str]
    entities: List[str] = []
    tool_hint: Optional[str] = None


async def extract_perception(user_input: str) -> PerceptionResult:
    """
    Uses LLMs to extract structured info:
    - intent: user’s high-level goal
    - entities: keywords or values
    - tool_hint: likely MCP tool name (optional)
    """

    prompt = f"""You are an AI that extracts structured facts from user input.

Available tools: {tool_context}

Input: "{user_input}"

You must output ONLY a valid JSON object with these exact keys:
- "intent": a brief phrase describing what the user wants (decompose multi-step tasks)
- "entities": a list of strings with keywords or values (e.g., ["F1", "standings", "email"])
- "tool_hint": name of the MCP tool that might be useful, or null if none
- "user_input": the exact input text

IMPORTANT GUIDANCE FOR INTENT:
- If the user wants to EMAIL a GOOGLE SHEET with data, the intent should reflect BOTH actions: "create sheet and email it"
- Do NOT oversimplify multi-step tasks into single actions
- Preserve the full workflow in the intent description

IMPORTANT: Output ONLY the JSON object. No explanation, no markdown formatting, no code blocks.

Example 1 (multi-step task):
Input: "email me F1 standings as a Google Sheet"
Output: {{"intent": "create F1 sheet and email it", "entities": ["F1", "standings", "Google Sheets", "email"], "tool_hint": "google", "user_input": "email me F1 standings as a Google Sheet"}}

Example 2 (simple task):
Input: "send me an email"
Output: {{"intent": "send email", "entities": ["email"], "tool_hint": "google", "user_input": "send me an email"}}

Example 3 (data retrieval only):
Input: "get F1 standings"
Output: {{"intent": "get F1 standings", "entities": ["F1", "standings"], "tool_hint": "search", "user_input": "get F1 standings"}}

Now output the JSON for: "{user_input}":"""

    try:
        response = await model.generate_text(prompt)

        # Clean up raw if wrapped in markdown-style ```json
        raw = response.strip()
        if not raw or raw.lower() in ["none", "null", "undefined"]:
            raise ValueError("Empty or null model output")

        # Clean and parse - handle various markdown formats
        clean = re.sub(r"```json\s*", "", raw, flags=re.MULTILINE)
        clean = re.sub(r"```\s*", "", clean, flags=re.MULTILINE)  # Remove ALL ``` markers
        clean = clean.strip()

        # Try to extract JSON by finding balanced braces
        # Find the first { and then match balanced braces
        start_idx = clean.find('{')
        if start_idx != -1:
            brace_count = 0
            end_idx = start_idx
            for i in range(start_idx, len(clean)):
                if clean[i] == '{':
                    brace_count += 1
                elif clean[i] == '}':
                    brace_count -= 1
                    if brace_count == 0:
                        end_idx = i + 1
                        break
            if brace_count == 0:
                clean = clean[start_idx:end_idx]

        try:
            # Remove control characters that can break JSON parsing
            clean = re.sub(r'[\x00-\x1f\x7f-\x9f]', '', clean)
            parsed = json.loads(clean)
        except Exception as json_error:
            print(f"[perception] JSON parsing failed: {json_error}")
            print(f"[perception] Raw output: {raw[:600]}...")
            print(f"[perception] Cleaned output: {clean[:600]}...")
            # Return a minimal valid perception instead of crashing
            return PerceptionResult(
                user_input=user_input,
                intent="continue task",
                entities=[],
                tool_hint=None
            )

        # Ensure Keys
        if not isinstance(parsed, dict):
            raise ValueError("Parsed LLM output is not a dict")
        if "user_input" not in parsed:
            parsed["user_input"] = user_input
        if "intent" not in parsed:
            parsed['intent'] = None
        # Fix common issues
        if isinstance(parsed.get("entities"), dict):
            parsed["entities"] = list(parsed["entities"].values())

        parsed["user_input"] = user_input  # overwrite or insert safely
        return PerceptionResult(**parsed)


    except Exception as e:
        print(f"[perception] ⚠️ LLM perception failed: {e}")
        return PerceptionResult(user_input=user_input)
