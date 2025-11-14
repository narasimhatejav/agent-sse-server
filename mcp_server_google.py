#!/usr/bin/env python3
"""
Google Workspace MCP Server
Provides tools for Google Sheets and Gmail integration
"""

from mcp.server.fastmcp import FastMCP, Context
import sys
import os
from google.oauth2.credentials import Credentials
from google.oauth2 import service_account
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from email.mime.text import MIMEText
import base64
from datetime import datetime
from dotenv import load_dotenv
import json
import pickle
from pathlib import Path

load_dotenv()

mcp = FastMCP("Google-Workspace")

# Load Google credentials
GOOGLE_CREDENTIALS_PATH = os.getenv("GOOGLE_CREDENTIALS_PATH", "./google_credentials.json")
YOUR_EMAIL = os.getenv("YOUR_EMAIL", "")
TOKEN_PICKLE_PATH = "/Users/narasimhateja/claude/eag/sse_mcp/s8_share/credentials/token.pickle"

SCOPES = [
    'https://www.googleapis.com/auth/spreadsheets',
    'https://www.googleapis.com/auth/gmail.send'
]


def get_google_credentials():
    """Load Google OAuth2 credentials (supports both OAuth2 and Service Account)"""
    try:
        print(f"[DEBUG] Attempting to load credentials from: {GOOGLE_CREDENTIALS_PATH}", file=sys.stderr)
        print(f"[DEBUG] File exists: {os.path.exists(GOOGLE_CREDENTIALS_PATH)}", file=sys.stderr)
        print(f"[DEBUG] Current working directory: {os.getcwd()}", file=sys.stderr)

        # Check if we have a saved token
        if os.path.exists(TOKEN_PICKLE_PATH):
            print(f"[DEBUG] Loading saved token from {TOKEN_PICKLE_PATH}", file=sys.stderr)
            with open(TOKEN_PICKLE_PATH, 'rb') as token:
                credentials = pickle.load(token)
                if credentials and credentials.valid:
                    print(f"[DEBUG] Loaded valid credentials from token.pickle", file=sys.stderr)
                    return credentials
                print(f"[DEBUG] Saved token is invalid or expired", file=sys.stderr)

        # Try to load as service account first
        try:
            credentials = service_account.Credentials.from_service_account_file(
                GOOGLE_CREDENTIALS_PATH,
                scopes=SCOPES
            )
            print(f"[DEBUG] Loaded Service Account credentials", file=sys.stderr)
            return credentials
        except Exception as sa_error:
            print(f"[DEBUG] Not a service account file: {sa_error}", file=sys.stderr)

        # If not service account, use OAuth2 flow
        print(f"[DEBUG] Using OAuth2 flow for user credentials", file=sys.stderr)
        flow = InstalledAppFlow.from_client_secrets_file(
            GOOGLE_CREDENTIALS_PATH,
            SCOPES
        )
        credentials = flow.run_local_server(port=0)

        # Save the credentials for future use
        with open(TOKEN_PICKLE_PATH, 'wb') as token:
            pickle.dump(credentials, token)
        print(f"[DEBUG] OAuth2 credentials obtained and saved", file=sys.stderr)

        return credentials

    except Exception as e:
        print(f"[ERROR] Error loading credentials: {e}", file=sys.stderr)
        import traceback
        traceback.print_exc(file=sys.stderr)
        return None


@mcp.tool()
async def create_f1_sheet(ctx: Context, standings_data: str) -> str:
    """
    Create a Google Sheet with F1 standings data.

    **WORKFLOW:** This tool MUST be called AFTER get_f1_standings and BEFORE send_gmail
    when the user wants to email F1 standings as a sheet.

    Args:
        ctx: MCP context for logging
        standings_data: F1 standings in text format (from get_f1_standings)

    Returns:
        Google Sheets URL (use this URL in send_gmail body parameter)
    """
    try:
        await ctx.info("Creating Google Sheet for F1 standings")

        credentials = get_google_credentials()
        if not credentials:
            return "Error: Could not load Google credentials"

        # Build the Sheets API service
        service = build('sheets', 'v4', credentials=credentials)

        # Parse the standings data into rows
        lines = standings_data.strip().split('\n')
        sheet_data = []

        # Add header
        sheet_data.append(['Position', 'Driver Name', 'Points'])

        # Parse each driver line
        for line in lines:
            # Skip header and separator lines
            if '🏎️' in line or '===' in line or not line.strip():
                continue

            # Parse format: "  1. Lando Norris               390 pts"
            parts = line.strip().split('.')
            if len(parts) >= 2:
                position = parts[0].strip()
                rest = '.'.join(parts[1:])

                # Split by 'pts' to separate name and points
                if 'pts' in rest:
                    name_points = rest.split('pts')[0].strip()
                    # Extract points (last number)
                    words = name_points.split()
                    if words:
                        points = words[-1]
                        name = ' '.join(words[:-1])
                        sheet_data.append([position, name, points])

        # Create a new spreadsheet
        spreadsheet = {
            'properties': {
                'title': f'F1 Driver Standings - {datetime.now().strftime("%Y-%m-%d %H:%M")}'
            },
            'sheets': [{
                'properties': {
                    'title': 'Standings'
                }
            }]
        }

        result = service.spreadsheets().create(
            body=spreadsheet,
            fields='spreadsheetId,spreadsheetUrl,sheets.properties'
        ).execute()

        spreadsheet_id = result.get('spreadsheetId')
        spreadsheet_url = result.get('spreadsheetUrl')
        sheet_id = result['sheets'][0]['properties']['sheetId']

        # Write data to the sheet
        range_name = 'Standings!A1'
        body = {
            'values': sheet_data
        }

        service.spreadsheets().values().update(
            spreadsheetId=spreadsheet_id,
            range=range_name,
            valueInputOption='RAW',
            body=body
        ).execute()

        # Format the header row (bold)
        requests = [{
            'repeatCell': {
                'range': {
                    'sheetId': sheet_id,
                    'startRowIndex': 0,
                    'endRowIndex': 1
                },
                'cell': {
                    'userEnteredFormat': {
                        'textFormat': {
                            'bold': True
                        }
                    }
                },
                'fields': 'userEnteredFormat.textFormat.bold'
            }
        }]

        service.spreadsheets().batchUpdate(
            spreadsheetId=spreadsheet_id,
            body={'requests': requests}
        ).execute()

        await ctx.info(f"Created spreadsheet: {spreadsheet_url}")
        return spreadsheet_url

    except HttpError as e:
        await ctx.error(f"Google Sheets API error: {str(e)}")
        return f"Error: Google Sheets API error: {str(e)}"
    except Exception as e:
        await ctx.error(f"Failed to create sheet: {str(e)}")
        import traceback
        traceback.print_exc()
        return f"Error: Failed to create Google Sheet: {str(e)}"


@mcp.tool()
async def send_gmail(ctx: Context, to_email: str, subject: str, body: str) -> list:
    """
    Send an email via Gmail with SSE progress updates.

    **WORKFLOW:** If emailing a Google Sheet, call create_f1_sheet FIRST to get the URL,
    then include that URL in the body parameter.

    Args:
        ctx: MCP context for logging
        to_email: Recipient email address
        subject: Email subject
        body: Email body (MUST include the Google Sheets URL if emailing a sheet)

    Returns:
        List of SSE progress events with type, progress, and message fields
    """
    events = []  # Collect all SSE events
    try:
        # Step 1: Initializing (0%)
        events.append({
            "type": "progress",
            "progress": 0.0,
            "message": f"Initializing email to {to_email}..."
        })
        await ctx.info(f"[0%] Initializing email to {to_email}...")
        print(f"[send_gmail] [0%] Initializing email to {to_email}...", file=sys.stderr)

        # Step 2: Loading credentials (20%)
        events.append({
            "type": "progress",
            "progress": 0.2,
            "message": "Loading Google credentials..."
        })
        await ctx.info(f"[20%] Loading Google credentials...")
        print(f"[send_gmail] [20%] Loading Google credentials...", file=sys.stderr)

        credentials = get_google_credentials()
        if not credentials:
            error_msg = "Error: Could not load Google credentials"
            await ctx.error(error_msg)
            events.append({
                "type": "error",
                "message": error_msg
            })
            return events

        # Step 3: Building Gmail service (40%)
        events.append({
            "type": "progress",
            "progress": 0.4,
            "message": "Connecting to Gmail API..."
        })
        await ctx.info(f"[40%] Connecting to Gmail API...")
        print(f"[send_gmail] [40%] Connecting to Gmail API...", file=sys.stderr)

        service = build('gmail', 'v1', credentials=credentials)

        # Step 4: Creating email message (60%)
        events.append({
            "type": "progress",
            "progress": 0.6,
            "message": "Composing email message..."
        })
        await ctx.info(f"[60%] Composing email message...")
        print(f"[send_gmail] [60%] Composing email message...", file=sys.stderr)

        message = MIMEText(body)
        message['to'] = to_email
        message['subject'] = subject

        # Step 5: Encoding message (70%)
        events.append({
            "type": "progress",
            "progress": 0.7,
            "message": "Encoding email content..."
        })
        await ctx.info(f"[70%] Encoding email content...")
        print(f"[send_gmail] [70%] Encoding email content...", file=sys.stderr)

        raw_message = base64.urlsafe_b64encode(message.as_bytes()).decode('utf-8')

        # Step 6: Sending email (80%)
        events.append({
            "type": "progress",
            "progress": 0.8,
            "message": "Sending email via Gmail API..."
        })
        await ctx.info(f"[80%] Sending email via Gmail API...")
        print(f"[send_gmail] [80%] Sending email via Gmail API...", file=sys.stderr)

        send_message = service.users().messages().send(
            userId='me',
            body={'raw': raw_message}
        ).execute()

        # Step 7: Success (100%)
        message_id = send_message['id']
        success_msg = f"✅ Email sent successfully to {to_email} (Message ID: {message_id})"

        events.append({
            "type": "progress",
            "progress": 1.0,
            "message": success_msg
        })

        await ctx.info(f"[100%] {success_msg}")
        print(f"[send_gmail] [100%] {success_msg}", file=sys.stderr)

        # Final result event
        events.append({
            "type": "result",
            "message": success_msg,
            "details": {
                "to": to_email,
                "subject": subject,
                "message_id": message_id
            }
        })

        return events

    except HttpError as e:
        error_msg = f"Gmail API error: {str(e)}"
        await ctx.error(error_msg)
        print(f"[send_gmail] ❌ {error_msg}", file=sys.stderr)
        events.append({
            "type": "error",
            "message": f"Error: {error_msg}"
        })
        return events
    except Exception as e:
        error_msg = f"Failed to send email: {str(e)}"
        await ctx.error(error_msg)
        import traceback
        traceback.print_exc(file=sys.stderr)
        print(f"[send_gmail] ❌ {error_msg}", file=sys.stderr)
        events.append({
            "type": "error",
            "message": f"Error: {error_msg}"
        })
        return events


if __name__ == "__main__":
    print("=" * 50, file=sys.stderr)
    print("MCP Server Google - SSE Mode", file=sys.stderr)
    print("=" * 50, file=sys.stderr)
    print(f"Available tools: {[tool for tool in dir(mcp) if not tool.startswith('_')]}", file=sys.stderr)
    print("\n🚀 Starting SSE HTTP Server...", file=sys.stderr)
    print("The server will run on http://localhost:8000", file=sys.stderr)
    print("Press Ctrl+C to stop\n", file=sys.stderr)

    # Only run in SSE/HTTP mode (no STDIO)
    mcp.run()

    print("\n" + "=" * 50, file=sys.stderr)
    print("Shutting down...", file=sys.stderr)
    print("=" * 50, file=sys.stderr)
