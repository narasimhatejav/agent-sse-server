# core/loop.py

import asyncio
import sys
from core.context import AgentContext
from core.session import MultiMCP
from core.strategy import decide_next_action
from modules.perception import extract_perception, PerceptionResult
from modules.action import ToolCallResult, parse_function_call
from modules.memory import MemoryItem
import json


class AgentLoop:
    def __init__(self, user_input: str, dispatcher: MultiMCP):
        self.context = AgentContext(user_input)
        self.mcp = dispatcher
        self.tools = dispatcher.get_all_tools()
        self.last_tool_result = None  # Track last tool result
        self.last_tool_name = None  # Track last tool name
        self.last_sheet_url = None  # Track last Google Sheets URL

    def tool_expects_input(self, tool_name: str) -> bool:
        tool = next((t for t in self.tools if getattr(t, "name", None) == tool_name), None)
        if not tool:
            return False
        parameters = getattr(tool, "parameters", {})
        return list(parameters.keys()) == ["input"]

    

    async def run(self) -> str:
        print(f"[agent] Starting session: {self.context.session_id}")

        try:
            max_steps = self.context.agent_profile.max_steps
            query = self.context.user_input

            for step in range(max_steps):
                self.context.step = step
                print(f"[loop] Step {step + 1} of {max_steps}")

                # 🧠 Perception
                perception_raw = await extract_perception(query)


                # ✅ Exit cleanly on FINAL_ANSWER
                # ✅ Handle string outputs safely before trying to parse
                if isinstance(perception_raw, str):
                    pr_str = perception_raw.strip()
                    
                    # Clean exit if it's a FINAL_ANSWER
                    if pr_str.startswith("FINAL_ANSWER:"):
                        self.context.final_answer = pr_str
                        break

                    # Detect LLM echoing the prompt
                    if "Your last tool produced this result" in pr_str or "Original user task:" in pr_str:
                        print("[perception] ⚠️ LLM likely echoed prompt. No actionable plan.")
                        self.context.final_answer = "FINAL_ANSWER: [no result]"
                        break

                    # Try to decode stringified JSON if it looks valid
                    try:
                        perception_raw = json.loads(pr_str)
                    except json.JSONDecodeError:
                        print("[perception] ⚠️ LLM response was neither valid JSON nor actionable text.")
                        self.context.final_answer = "FINAL_ANSWER: [no result]"
                        break


                # ✅ Try parsing PerceptionResult
                if isinstance(perception_raw, PerceptionResult):
                    perception = perception_raw
                else:
                    try:
                        # Attempt to parse stringified JSON if needed
                        if isinstance(perception_raw, str):
                            perception_raw = json.loads(perception_raw)
                        perception = PerceptionResult(**perception_raw)
                    except Exception as e:
                        print(f"[perception] ⚠️ LLM perception failed: {e}")
                        print(f"[perception] Raw output: {perception_raw}")
                        break

                print(f"[perception] Intent: {perception.intent}, Hint: {perception.tool_hint}")

                # 💾 Memory Retrieval
                retrieved = self.context.memory.retrieve(
                    query=query,
                    top_k=self.context.agent_profile.memory_config["top_k"],
                    type_filter=self.context.agent_profile.memory_config.get("type_filter", None),
                    session_filter=self.context.session_id
                )
                print(f"[memory] Retrieved {len(retrieved)} memories")

                # 📊 Planning (via strategy)
                plan = await decide_next_action(
                    context=self.context,
                    perception=perception,
                    memory_items=retrieved,
                    all_tools=self.tools
                )
                print(f"[plan] {plan}")

                if "FINAL_ANSWER:" in plan:
                    # Optionally extract the final answer portion
                    final_lines = [line for line in plan.splitlines() if line.strip().startswith("FINAL_ANSWER:")]
                    if final_lines:
                        self.context.final_answer = final_lines[-1].strip()
                    else:
                        self.context.final_answer = "FINAL_ANSWER: [result found, but could not extract]"
                    break


                # ⚙️ Tool Execution
                try:
                    tool_name, arguments = parse_function_call(plan)

                    # Auto-inject standings_data for create_f1_sheet if not provided
                    if tool_name == "create_f1_sheet":
                        if 'standings_data' not in arguments or not arguments['standings_data'] or len(str(arguments.get('standings_data', ''))) < 100:
                            if self.last_tool_name == "get_f1_standings" and self.last_tool_result:
                                print(f"[loop] Auto-injecting F1 standings data from previous get_f1_standings call")
                                arguments['standings_data'] = self.last_tool_result

                    # Auto-inject sheet URL into email body if it contains a placeholder
                    if tool_name == "send_gmail" and self.last_sheet_url:
                        body = arguments.get('body', '')
                        # Check if body has placeholders or is missing the URL
                        if '{' in body or 'from previous step' in body.lower() or 'docs.google.com/spreadsheets' not in body:
                            print(f"[loop] Auto-injecting sheet URL into email body")
                            # Replace placeholders with actual URL
                            body = body.replace('{Google Sheets URL from previous step}', self.last_sheet_url)
                            body = body.replace('{sheet_url}', self.last_sheet_url)
                            # If no URL in body at all, add it
                            if 'docs.google.com/spreadsheets' not in body:
                                body = f"{body}\n\n{self.last_sheet_url}"
                            arguments['body'] = body

                    if self.tool_expects_input(tool_name):
                        tool_input = {'input': arguments} if not (isinstance(arguments, dict) and 'input' in arguments) else arguments
                    else:
                        tool_input = arguments

                    response = await self.mcp.call_tool(tool_name, tool_input)

                    # DEBUG: Print response structure
                    print(f"[DEBUG] Response type: {type(response)}", file=sys.stderr)
                    print(f"[DEBUG] Response.content type: {type(response.content)}", file=sys.stderr)
                    if isinstance(response.content, list):
                        print(f"[DEBUG] Response.content length: {len(response.content)}", file=sys.stderr)
                        if len(response.content) > 0:
                            print(f"[DEBUG] First content item type: {type(response.content[0])}", file=sys.stderr)
                            print(f"[DEBUG] First content item: {response.content[0]}", file=sys.stderr)

                    # ✅ Safe TextContent parsing
                    # Handle SSE streaming responses (for tools like send_gmail)
                    if tool_name == "send_gmail":
                        # send_gmail returns multiple TextContent items, each with a JSON event
                        result_str = ""  # Initialize to avoid NoneType error
                        try:
                            if isinstance(response.content, list) and len(response.content) > 0:
                                print(f"[action] {tool_name} → SSE Stream:")
                                for content_item in response.content:
                                    if hasattr(content_item, 'text'):
                                        try:
                                            event = json.loads(content_item.text)
                                            if isinstance(event, dict):
                                                event_type = event.get('type')
                                                message = event.get('message', '')
                                                if event_type == 'progress':
                                                    progress = event.get('progress', 0) * 100
                                                    print(f"  [{progress:.0f}%] {message}")
                                                elif event_type == 'result':
                                                    print(f"  ✅ {message}")
                                                    result_str = message  # Use final result message
                                                elif event_type == 'error':
                                                    print(f"  ❌ {message}")
                                                    result_str = message
                                        except json.JSONDecodeError:
                                            pass  # Skip malformed JSON
                            else:
                                result_str = str(response.content)
                                print(f"[action] {tool_name} → {result_str}")
                        except Exception as e:
                            result_str = f"Error processing SSE events: {str(e)}"
                            print(f"[action] {tool_name} → {result_str}")
                    else:
                        # Regular tool response handling
                        if hasattr(response.content, 'text'):
                            raw = response.content.text
                        elif isinstance(response.content, list) and len(response.content) > 0:
                            raw = response.content[0].text if hasattr(response.content[0], 'text') else str(response.content[0])
                        else:
                            raw = str(response.content)

                        try:
                            result_obj = json.loads(raw) if raw.strip().startswith("{") else raw
                        except json.JSONDecodeError:
                            result_obj = raw

                        result_str = result_obj.get("markdown") if isinstance(result_obj, dict) else str(result_obj)
                        print(f"[action] {tool_name} → {result_str}")

                    # Store last tool result for auto-injection
                    self.last_tool_result = result_str
                    self.last_tool_name = tool_name

                    # If create_f1_sheet was called, store the sheet URL
                    if tool_name == "create_f1_sheet":
                        self.last_sheet_url = result_str.strip()
                        print(f"[action] 📋 Stored sheet URL: {self.last_sheet_url}")

                    # 🧠 Add memory
                    memory_item = MemoryItem(
                        text=f"{tool_name}({arguments}) → {result_str}",
                        type="tool_output",
                        tool_name=tool_name,
                        user_query=query,
                        tags=[tool_name],
                        session_id=self.context.session_id
                    )
                    self.context.add_memory(memory_item)

                    # 🔁 Next query - Task-specific guidance based on tool executed
                    if tool_name == "get_f1_standings":
                        query = f"""Original user task: {self.context.user_input}

    Your last tool (get_f1_standings) produced this result:

    {result_str}

    NEXT STEP: The user wants to EMAIL this as a Google Sheet.
    You MUST create the sheet first by calling create_f1_sheet.
    Do NOT skip to send_gmail - create the sheet first.

    Return the next FUNCTION_CALL:"""

                    elif tool_name == "create_f1_sheet":
                        query = f"""Original user task: {self.context.user_input}

    Your last tool (create_f1_sheet) produced this Google Sheets URL:

    {result_str}

    NEXT STEP: Email this sheet URL to the user by calling send_gmail.
    Include the URL above in the body parameter.

    Return the next FUNCTION_CALL:"""

                    elif tool_name == "send_gmail":
                        # Email sent successfully - check if this completes the task
                        if "sent successfully" in result_str.lower() or "✅" in result_str:
                            self.context.final_answer = f"FINAL_ANSWER: {result_str}"
                            break
                        else:
                            # Email failed, let agent decide what to do
                            query = f"""Original user task: {self.context.user_input}

    Your last tool (send_gmail) produced this result:

    {result_str}

    If this fully answers the task, return:
    FINAL_ANSWER: your answer

    Otherwise, return the next FUNCTION_CALL."""

                    else:
                        query = f"""Original user task: {self.context.user_input}

    Your last tool produced this result:

    {result_str}

    If this fully answers the task, return:
    FINAL_ANSWER: your answer

    Otherwise, return the next FUNCTION_CALL."""
                except Exception as e:
                    print(f"[error] Tool execution failed: {e}")
                    break

        except Exception as e:
            print(f"[agent] Session failed: {e}")

        return self.context.final_answer or "FINAL_ANSWER: [no result]"


