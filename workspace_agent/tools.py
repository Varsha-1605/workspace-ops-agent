import base64
import logging
import re
from datetime import datetime
from email.message import EmailMessage

import httplib2
from google.auth.exceptions import TransportError
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from pydantic import ValidationError

from workspace_agent.google_auth import get_google_credentials
from workspace_agent.models import CreateEventInput, ReadSheetInput, SendEmailInput
from workspace_agent.safety_checks import (
    check_recipients_allowed,
    check_not_duplicate,
    check_tool_allowed,
    finish_action,
    is_write_tool,
    make_action_key,
    start_action,
)

logger = logging.getLogger(__name__)

SHEET_URL_PATTERN = re.compile(r"/spreadsheets/d/([a-zA-Z0-9_-]+)")


def read_sheet(sheet_id: str, cell_range: str) -> dict:
    """Read a sheet range through the Sheets API.

    Args:
        sheet_id: Sheet ID or full sheet URL.
        cell_range: Range in A1 notation, for example 'Tasks!A1:E50'.

    Returns:
        ok and the rows as dicts keyed by the header row, or ok False and an error.
    """
    sheet_id = extract_sheet_id(sheet_id)
    try:
        service = build("sheets", "v4", credentials=get_google_credentials(), cache_discovery=False)
        response = (
            service.spreadsheets()
            .values()
            .get(spreadsheetId=sheet_id, range=cell_range)
            .execute()
        )
    except HttpError as error:
        logger.error("Sheets API error %s for range %s", error.resp.status, cell_range)
        return {"ok": False, "error": explain_sheets_error(error, cell_range)}
    except (TransportError, httplib2.HttpLib2Error, OSError):
        logger.error("Could not reach Google Sheets")
        return {"ok": False, "error": "Could not reach Google Sheets. Check the internet connection and try again."}

    rows = rows_to_dicts(response.get("values", []))
    if not rows:
        return {"ok": True, "rows": [], "note": "The range is empty or has only a header row."}
    return {"ok": True, "rows": rows}


def extract_sheet_id(sheet_id_or_url: str) -> str:
    """Get the sheet ID from a sheet ID or a full sheet URL.

    Args:
        sheet_id_or_url: Sheet ID or full sheet URL.

    Returns:
        The sheet ID.
    """
    match = SHEET_URL_PATTERN.search(sheet_id_or_url)
    return match.group(1) if match else sheet_id_or_url.strip()


def rows_to_dicts(values: list[list[str]]) -> list[dict]:
    """Turn raw sheet values into dicts, keeping columns aligned and skipping blank rows.

    Args:
        values: Rows from the Sheets API; the first row is the header.

    Returns:
        One dict per non-blank row.
    """
    if not values:
        return []

    headers = [header.strip() or f"column_{index + 1}" for index, header in enumerate(values[0])]
    rows = []
    for row in values[1:]:
        if not any(str(cell).strip() for cell in row):
            continue
        # pad short rows: the API drops trailing empty cells
        padded = row + [""] * (len(headers) - len(row))
        rows.append({header: str(cell).strip() for header, cell in zip(headers, padded)})
    return rows


def explain_sheets_error(error: HttpError, cell_range: str) -> str:
    """Turn a Sheets API error into a clear message.

    Args:
        error: The API error.
        cell_range: Range that was requested.

    Returns:
        The message.
    """
    status = error.resp.status
    if status == 400:
        return f"Bad range '{cell_range}'. Check the tab name and cells, for example 'Tasks!A1:D50'."
    if status == 403:
        return "No access to this sheet. Make sure the signed-in account can open it and the Sheets API is enabled."
    if status == 404:
        return "Sheet not found. Check the sheet ID or URL."
    if status == 429:
        return "Google Sheets rate limit reached. Try again in a minute."
    return f"Google Sheets error ({status}). Try again later."


def send_email(to: list[str], subject: str, body: str) -> dict:
    """Send an email through Gmail to allowed recipients only.

    Args:
        to: Recipient addresses.
        subject: Single-line subject.
        body: Email body.

    Returns:
        ok, the Gmail message ID and recipients, or ok False and an error.
    """
    recipients = clean_email_list(to)
    subject = subject.strip()
    body = body.strip()

    if not subject:
        return {"ok": False, "error": "Email subject is empty."}
    if not body:
        return {"ok": False, "error": "Email body is empty."}
    # a line break could add hidden headers like Bcc
    if "\n" in subject or "\r" in subject:
        return {"ok": False, "error": "Email subject must be a single line."}

    blocked_reason = check_recipients_allowed(recipients)
    if blocked_reason:
        return {"ok": False, "error": blocked_reason}

    message = EmailMessage()
    message["To"] = ", ".join(recipients)
    message["Subject"] = subject
    message.set_content(body)
    raw_message = base64.urlsafe_b64encode(message.as_bytes()).decode()

    try:
        service = build("gmail", "v1", credentials=get_google_credentials(), cache_discovery=False)
        sent = service.users().messages().send(userId="me", body={"raw": raw_message}).execute()
    except HttpError as error:
        logger.error("Gmail API error %s", error.resp.status)
        return {"ok": False, "error": explain_gmail_error(error)}
    except (TransportError, httplib2.HttpLib2Error, OSError):
        logger.error("Could not reach Gmail")
        return {"ok": False, "error": "Could not reach Gmail. Check the internet connection and try again."}

    return {"ok": True, "message_id": sent["id"], "sent_to": recipients}


def clean_email_list(emails: list[str] | str) -> list[str]:
    """Trim, lowercase and remove repeated addresses.

    Args:
        emails: A list of addresses or a comma-separated string.

    Returns:
        The cleaned list, in the original order.
    """
    if isinstance(emails, str):
        emails = emails.split(",")
    cleaned = [email.strip().lower() for email in emails if email.strip()]
    return list(dict.fromkeys(cleaned))


def explain_gmail_error(error: HttpError) -> str:
    """Turn a Gmail API error into a clear message.

    Args:
        error: The API error.

    Returns:
        The message.
    """
    status = error.resp.status
    if status == 400:
        return "Gmail rejected the email. Check the addresses and content."
    if status == 403:
        return "No permission to send email. Make sure the Gmail API is enabled and sign-in allowed sending."
    if status == 429:
        return "Gmail rate limit reached. Try again in a minute."
    return f"Gmail error ({status}). Try again later."


def create_event(title: str, start_time: str, end_time: str, attendees: list[str] | None = None) -> dict:
    """Create a Google Calendar event and invite allowed attendees only.

    Args:
        title: Single-line event title.
        start_time: ISO 8601 with a timezone.
        end_time: ISO 8601 with a timezone, after the start.
        attendees: Attendee addresses, or None.

    Returns:
        ok, the event ID, link, times and attendees, or ok False and an error.
    """
    title = title.strip()
    if not title:
        return {"ok": False, "error": "Event title is empty."}
    if "\n" in title or "\r" in title:
        return {"ok": False, "error": "Event title must be a single line."}

    start, error = parse_event_time(start_time, "Start time")
    if error:
        return {"ok": False, "error": error}
    end, error = parse_event_time(end_time, "End time")
    if error:
        return {"ok": False, "error": error}
    if end <= start:
        return {"ok": False, "error": "End time must be after the start time."}
    if start < datetime.now(start.tzinfo):
        return {"ok": False, "error": "Start time is in the past."}

    guest_list = clean_email_list(attendees or [])
    if guest_list:
        blocked_reason = check_recipients_allowed(guest_list)
        if blocked_reason:
            return {"ok": False, "error": blocked_reason}

    event_body = {
        "summary": title,
        "start": {"dateTime": start.isoformat()},
        "end": {"dateTime": end.isoformat()},
        "attendees": [{"email": email} for email in guest_list],
    }

    try:
        service = build("calendar", "v3", credentials=get_google_credentials(), cache_discovery=False)
        if find_same_event(service, title, start, end):
            return {"ok": False, "error_type": "duplicate", "error": f"Duplicate: an event '{title}' at this time already exists."}
        event = (
            service.events()
            .insert(calendarId="primary", body=event_body, sendUpdates="all")
            .execute()
        )
    except HttpError as error:
        logger.error("Calendar API error %s", error.resp.status)
        return {"ok": False, "error": explain_calendar_error(error)}
    except (TransportError, httplib2.HttpLib2Error, OSError):
        logger.error("Could not reach Google Calendar")
        return {"ok": False, "error": "Could not reach Google Calendar. Check the internet connection and try again."}

    return {
        "ok": True,
        "event_id": event["id"],
        "link": event.get("htmlLink", ""),
        "start": start.isoformat(),
        "end": end.isoformat(),
        "attendees": guest_list,
    }


def find_same_event(service, title: str, start: datetime, end: datetime) -> bool:
    """Check Google Calendar for an event with the same title and start time.

    Args:
        service: Calendar API service.
        title: Event title.
        start: Start time.
        end: End time.

    Returns:
        True if such an event already exists.
    """
    existing = (
        service.events()
        .list(calendarId="primary", timeMin=start.isoformat(), timeMax=end.isoformat(), singleEvents=True, q=title)
        .execute()
    )
    for event in existing.get("items", []):
        event_start = event.get("start", {}).get("dateTime")
        if (
            event.get("summary", "").strip().lower() == title.lower()
            and event_start
            and datetime.fromisoformat(event_start) == start
        ):
            return True
    return False


def parse_event_time(value: str, label: str) -> tuple[datetime | None, str | None]:
    """Parse an ISO 8601 time that has a timezone.

    Args:
        value: Time text from the model or user.
        label: 'Start time' or 'End time', used in the error.

    Returns:
        The parsed time and None, or None and an error message.
    """
    try:
        parsed = datetime.fromisoformat(value.strip())
    except ValueError:
        return None, f"{label} '{value}' is not a valid date and time. Use ISO 8601, for example 2026-12-20T15:00:00+05:30."
    if parsed.tzinfo is None:
        return None, f"{label} '{value}' has no timezone. Add one, for example +05:30."
    return parsed, None


def explain_calendar_error(error: HttpError) -> str:
    """Turn a Calendar API error into a clear message.

    Args:
        error: The API error.

    Returns:
        The message.
    """
    status = error.resp.status
    if status == 400:
        return "Google Calendar rejected the event. Check the times and attendees."
    if status == 403:
        return "No permission to create events. Make sure the Calendar API is enabled and sign-in allowed calendar access."
    if status == 404:
        return "Calendar not found."
    if status == 429:
        return "Google Calendar rate limit reached. Try again in a minute."
    return f"Google Calendar error ({status}). Try again later."


TOOLS = {
    "read_sheet": (ReadSheetInput, read_sheet),
    "send_email": (SendEmailInput, send_email),
    "create_event": (CreateEventInput, create_event),
}


def run_tool(tool_name: str, args: dict) -> dict:
    """Run a tool after the allowlist, input and duplicate checks, and log the outcome.

    Args:
        tool_name: Name of the tool.
        args: Arguments from the model or the human's edit.

    Returns:
        The tool result, or ok False and the reason it was refused.
    """
    result = run_tool_after_checks(tool_name, args)
    log_tool_result(tool_name, result)
    return result


def run_tool_after_checks(tool_name: str, args: dict) -> dict:
    """Run the allowlist, input and duplicate checks, then the tool itself.

    Args:
        tool_name: Name of the tool.
        args: Arguments from the model or the human's edit.

    Returns:
        The tool result, or ok False and the reason it was refused.
    """
    blocked_reason = check_tool_allowed(tool_name)
    if blocked_reason:
        return {"ok": False, "error": blocked_reason}

    input_model, tool_function = TOOLS[tool_name]
    try:
        validated = input_model.model_validate(args)
    except ValidationError as error:
        # error_type lets the agent count bad tries
        return {"ok": False, "error_type": "bad_input", "error": explain_bad_input(tool_name, error)}

    tool_args = validated.model_dump()
    if not is_write_tool(tool_name):
        return tool_function(**tool_args)

    action_key = make_action_key(tool_name, tool_args)
    duplicate_reason = start_action(action_key)
    if duplicate_reason:
        return {"ok": False, "error_type": "duplicate", "error": duplicate_reason}

    result = {"ok": False}
    try:
        result = tool_function(**tool_args)
    finally:
        finish_action(action_key, succeeded=result.get("ok", False))
    return result


def log_tool_result(tool_name: str, result: dict) -> None:
    """Log one line per tool call: who it went to on success, or why it was refused.

    Args:
        tool_name: Name of the tool.
        result: What the tool returned.
    """
    if not result.get("ok"):
        logger.warning("%s refused: %s", tool_name, result.get("error"))
    elif tool_name == "read_sheet":
        logger.info("read_sheet returned %d rows", len(result.get("rows", [])))
    elif tool_name == "send_email":
        logger.info("send_email sent to %s (message %s)", ", ".join(result["sent_to"]), result["message_id"])
    else:
        logger.info("create_event created %s for %s (attendees: %s)", result["event_id"], result["start"], ", ".join(result["attendees"]) or "none")


def check_before_approval(tool_name: str, args: dict) -> dict | None:
    """Check whether a write could run before asking the human.

    Args:
        tool_name: Name of the tool.
        args: Arguments from the model.

    Returns:
        The refusal if the action could never run, else None.
    """
    blocked_reason = check_tool_allowed(tool_name)
    if blocked_reason:
        return {"ok": False, "error": blocked_reason}

    input_model, _ = TOOLS[tool_name]
    try:
        tool_args = input_model.model_validate(args).model_dump()
    except ValidationError as error:
        return {"ok": False, "error_type": "bad_input", "error": explain_bad_input(tool_name, error)}

    recipients = tool_args.get("to") or tool_args.get("attendees") or []
    if recipients:
        blocked_reason = check_recipients_allowed(clean_email_list(recipients))
        if blocked_reason:
            return {"ok": False, "error": blocked_reason}

    duplicate_reason = check_not_duplicate(make_action_key(tool_name, tool_args))
    if duplicate_reason:
        return {"ok": False, "error_type": "duplicate", "error": duplicate_reason}
    return None


def explain_bad_input(tool_name: str, error: ValidationError) -> str:
    """Turn Pydantic validation errors into one clear message.

    Args:
        tool_name: Name of the tool.
        error: The validation error.

    Returns:
        The message.
    """
    problems = []
    for item in error.errors():
        field = ".".join(str(part) for part in item["loc"]) or "input"
        problems.append(f"{field}: {item['msg']}")
    return f"Bad input for {tool_name}: " + "; ".join(problems)
