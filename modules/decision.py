from typing import List, Optional
from modules.perception import PerceptionResult
from modules.memory import MemoryItem
from modules.model_manager import ModelManager
from dotenv import load_dotenv
import os
import asyncio

# Optional: import logger if available
try:
    from agent import log
except ImportError:
    import datetime
    def log(stage: str, msg: str):
        now = datetime.datetime.now().strftime("%H:%M:%S")
        print(f"[{now}] [{stage}] {msg}")

model = ModelManager()


async def generate_plan(
    perception: PerceptionResult,
    memory_items: List[MemoryItem],
    tool_descriptions: Optional[str] = None,
    step_num: int = 1,
    max_steps: int = 3
) -> str:
    """Generates the next step plan for the agent: either tool usage or final answer."""

    memory_texts = "\n".join(f"- {m.text}" for m in memory_items) or "None"
    tool_context = f"\nYou have access to the following tools:\n{tool_descriptions}" if tool_descriptions else ""

    prompt = f"""You are a reasoning-driven AI agent. Solve the user's request step-by-step by selecting ONE tool at a time.

CRITICAL OUTPUT FORMAT:
- Output ONLY ONE line
- That line must be EITHER "FUNCTION_CALL: tool_name|param1=value1|param2=value2" OR "FINAL_ANSWER: result"
- Do NOT output multiple function calls
- Do NOT include ctx parameter - it's provided automatically

Context:
- Step: {step_num} of {max_steps}
- User input: "{perception.user_input}"
- Intent: {perception.intent}
- Entities: {', '.join(perception.entities)}
- Tool hint: {perception.tool_hint or 'None'}

Previous steps (Memory):
{memory_texts}

Available tools:
{tool_context}

⚠️ CRITICAL F1 WORKFLOW RULES - CHECK FIRST:

IF the task involves emailing F1 standings as a Google Sheet, you MUST follow this EXACT sequence:
  Step 1: FUNCTION_CALL: get_f1_standings  (fetch F1 data)
  Step 2: FUNCTION_CALL: create_f1_sheet   (create Google Sheet with the data)
  Step 3: FUNCTION_CALL: send_gmail        (email the sheet URL)

WORKFLOW ENFORCEMENT - Check Memory to determine current step:
1. IF Memory shows "get_f1_standings" was called BUT NO "create_f1_sheet" found:
   → Your NEXT action MUST be: FUNCTION_CALL: create_f1_sheet
   → DO NOT skip to send_gmail
   → DO NOT output FINAL_ANSWER yet

2. IF Memory shows "create_f1_sheet" was called AND you see a Google Sheets URL:
   → Your NEXT action MUST be: FUNCTION_CALL: send_gmail
   → Include the sheet URL in the body parameter

3. IF Memory shows "send_gmail" was called with success message:
   → Output: FINAL_ANSWER: I have successfully sent the F1 standings sheet to your email

EXAMPLE - How to use sheet URLs in email:

If the user input contains text like:
"Your last tool produced this result: https://docs.google.com/spreadsheets/d/1ABC-xyz123/edit"

Then extract the URL and use it in send_gmail:
FUNCTION_CALL: send_gmail|to_email=narasimhatejav3@gmail.com|subject=F1 Driver Standings|body=Here is your F1 standings sheet: https://docs.google.com/spreadsheets/d/1ABC-xyz123/edit

CRITICAL INSTRUCTION FOR URLs:
1. Look in user input OR Memory for any text containing "https://docs.google.com/spreadsheets"
2. Extract the COMPLETE URL (everything from https:// to /edit)
3. Copy it EXACTLY into the body parameter
4. Do NOT use placeholders - use the actual URL string you see

CRITICAL Rules:
1. Output ONLY ONE LINE - either FUNCTION_CALL or FINAL_ANSWER
2. Do NOT combine multiple function calls on one line
3. Do NOT skip create_f1_sheet when emailing F1 data - follow the workflow above
4. Check Memory - use results from previous steps in your parameters
5. If you need to email a sheet link, you MUST create the sheet first
6. Use only the exact tool names from the "Available tools" list
7. For send_gmail, always include: to_email, subject, and body parameters
8. If this is step {max_steps}, you MUST use FINAL_ANSWER

SPECIAL: When calling create_f1_sheet:
- Do NOT pass standings_data parameter - it will be automatically injected from the previous get_f1_standings result
- Just call: FUNCTION_CALL: create_f1_sheet

MANDATORY STOP CONDITIONS - Check these FIRST before any other action:
- If the user input text above contains "Email sent successfully", STOP IMMEDIATELY
- If Memory contains "Email sent successfully", STOP IMMEDIATELY
- When you see "Email sent successfully", output EXACTLY this:
  FINAL_ANSWER: I have successfully sent the F1 standings sheet to your email

DO NOT CONTINUE after email is sent. DO NOT call any more tools. Just output FINAL_ANSWER.

Now, CHECK THE USER INPUT ABOVE. Does it say "Email sent successfully"?
- If YES: Output FINAL_ANSWER immediately
- If NO: What is your NEXT action (just ONE step)? Output only ONE line:"""



    try:
        raw = (await model.generate_text(prompt)).strip()
        log("plan", f"LLM output: {raw}")

        for line in raw.splitlines():
            if line.strip().startswith("FUNCTION_CALL:") or line.strip().startswith("FINAL_ANSWER:"):
                return line.strip()

        return "FINAL_ANSWER: [unknown]"

    except Exception as e:
        log("plan", f"⚠️ Planning failed: {e}")
        return "FINAL_ANSWER: [unknown]"

