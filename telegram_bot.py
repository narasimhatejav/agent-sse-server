#!/usr/bin/env python3
"""
Simple Telegram Bot that listens to messages and processes them via LLM Agent.
Flow: Telegram Message → Bot receives → Calls Agent → LLM processes → Bot sends response → Continue listening
"""

import asyncio
import os
import yaml
from datetime import datetime
from telegram import Update
from telegram.ext import Application, MessageHandler, filters, ContextTypes
from dotenv import load_dotenv
from core.loop import AgentLoop
from core.session import MultiMCP

# Load environment variables
load_dotenv()

TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID")

if not TELEGRAM_BOT_TOKEN:
    raise ValueError("TELEGRAM_BOT_TOKEN not found in .env file")

# Global MultiMCP instance (initialized once)
multi_mcp = None


def log(stage: str, msg: str):
    """Simple timestamped console logger."""
    now = datetime.now().strftime("%H:%M:%S")
    print(f"[{now}] [{stage}] {msg}")


async def initialize_mcp():
    """Initialize MultiMCP with server configs once."""
    global multi_mcp

    log("INIT", "Loading MCP server configs from profiles.yaml")
    with open("config/profiles.yaml", "r") as f:
        profile = yaml.safe_load(f)
        mcp_servers = profile.get("mcp_servers", [])

    multi_mcp = MultiMCP(server_configs=mcp_servers)
    log("INIT", "Initializing MultiMCP...")
    await multi_mcp.initialize()
    log("INIT", "✅ MultiMCP initialized successfully")


async def process_with_agent(user_message: str) -> str:
    """Process user message through the agent and return response."""
    try:
        log("AGENT", f"Processing message: {user_message[:50]}...")

        # Create agent instance with user input
        agent = AgentLoop(
            user_input=user_message,
            dispatcher=multi_mcp
        )

        # Run agent and get final response
        final_response = await agent.run()

        # Clean up the response
        response = final_response.replace("FINAL_ANSWER:", "").strip()
        log("AGENT", f"✅ Response generated: {response[:50]}...")

        return response

    except Exception as e:
        log("ERROR", f"Agent processing failed: {e}")
        return f"Sorry, I encountered an error processing your message: {str(e)}"


async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Handle incoming Telegram messages."""
    # Get message details
    message_text = update.message.text
    chat_id = update.message.chat_id
    user_name = update.message.from_user.first_name

    log("TELEGRAM", f"📨 Message from {user_name} (chat_id: {chat_id}): {message_text}")

    # Send typing indicator
    await update.message.chat.send_action("typing")

    # Process message through agent
    response = await process_with_agent(message_text)

    # Send response back to Telegram
    await update.message.reply_text(response)
    log("TELEGRAM", f"✅ Response sent to {user_name}")


async def main():
    """Main function to run the Telegram bot."""
    print("=" * 60)
    print("🤖 Telegram Bot Starting...")
    print("=" * 60)

    # Initialize MCP servers first
    await initialize_mcp()

    # Create Telegram application
    log("BOT", "Creating Telegram application...")
    application = Application.builder().token(TELEGRAM_BOT_TOKEN).build()

    # Add message handler for all text messages
    message_handler = MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message)
    application.add_handler(message_handler)

    log("BOT", "✅ Bot is ready and listening for messages...")
    print("=" * 60)
    print("✨ Send a message to your bot on Telegram to get started!")
    print("=" * 60)

    # Initialize and start the application
    await application.initialize()
    await application.start()
    await application.updater.start_polling(allowed_updates=Update.ALL_TYPES)

    # Keep the bot running
    try:
        # Run until interrupted
        await asyncio.Event().wait()
    finally:
        # Cleanup
        await application.updater.stop()
        await application.stop()
        await application.shutdown()


if __name__ == "__main__":
    try:
        # Check if there's already a running event loop
        try:
            loop = asyncio.get_running_loop()
            # If we're here, there's already a loop running
            log("BOT", "Using existing event loop")
            asyncio.create_task(main())
        except RuntimeError:
            # No loop running, create a new one
            asyncio.run(main())
    except KeyboardInterrupt:
        log("BOT", "🛑 Bot stopped by user")
    except Exception as e:
        log("FATAL", f"Bot crashed: {e}")
        import traceback
        traceback.print_exc()
