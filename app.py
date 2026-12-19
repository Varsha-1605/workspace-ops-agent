import json
import logging
import uuid

import streamlit as st
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.types import Command

from workspace_agent.graph import build_graph
from workspace_agent.logging_setup import setup_logging
from workspace_agent.safety_checks import UNTRUSTED_START, read_list_from_env

st.set_page_config(page_title="Workspace Ops Agent", page_icon="🗂️")
setup_logging()
logger = logging.getLogger("workspace_agent.app")


def start_new_conversation() -> None:
    """Reset the chat and start a new agent thread."""
    st.session_state.graph = build_graph()
    st.session_state.thread_id = str(uuid.uuid4())
    st.session_state.chat = []
    st.session_state.shown_count = 0
    st.session_state.pending_action = None
    st.session_state.approval_number = 0


def graph_config() -> dict:
    """Build the config that ties graph calls to this session's thread.

    Returns:
        Graph config with the session's thread ID.
    """
    return {"configurable": {"thread_id": st.session_state.thread_id}}


def run_graph(graph_input) -> None:
    """Run the agent until it replies or pauses for approval, and record the result.

    Args:
        graph_input: A new user message, or a Command that resumes a paused approval.
    """
    try:
        result = st.session_state.graph.invoke(graph_input, graph_config())
    except Exception as error:  # show a short message, never a stack trace
        logger.exception("Agent run failed")
        st.session_state.chat.append({"role": "assistant", "text": f"Something went wrong: {error.__class__.__name__}. Please try again."})
        st.session_state.pending_action = None
        return

    add_new_messages_to_chat()
    pending = result.get("__interrupt__")
    st.session_state.pending_action = pending[0].value if pending else None
    if pending:
        st.session_state.approval_number += 1


def add_new_messages_to_chat() -> None:
    """Copy new agent replies and tool results from the graph into the chat."""
    messages = st.session_state.graph.get_state(graph_config()).values.get("messages", [])
    for message in messages[st.session_state.shown_count:]:
        if isinstance(message, ToolMessage):
            st.session_state.chat.append({"role": "tool", "name": message.name, "content": message.content})
        elif isinstance(message, AIMessage) and message.content:
            st.session_state.chat.append({"role": "assistant", "text": message.content})
    st.session_state.shown_count = len(messages)


def show_chat() -> None:
    """Draw the chat history."""
    for item in st.session_state.chat:
        if item["role"] == "tool":
            show_tool_result(item)
        else:
            with st.chat_message(item["role"]):
                st.markdown(item["text"])


def show_tool_result(item: dict) -> None:
    """Draw one tool result as a ✅ / ⛔ line with the raw result inside.

    Args:
        item: Chat item with the tool name and its JSON result.
    """
    content = item["content"]
    if content.startswith(UNTRUSTED_START):
        succeeded, details = True, "Sheet data (passed to the model as untrusted data)"
    else:
        result = json.loads(content)
        succeeded, details = result.get("ok", False), result.get("error", "Done")
    label = f"{'✅' if succeeded else '⛔'} {item['name']}: {details}"
    with st.expander(label[:120]):
        st.code(content, language="json")


def show_approval_card(action: dict) -> None:
    """Draw the editable approval card and resume the agent on Approve or Reject.

    Args:
        action: The paused action: tool name and its arguments.
    """
    tool_name, args = action["tool"], action["args"]
    number = st.session_state.approval_number

    with st.container(border=True):
        st.subheader(f"Approval needed: {tool_name}")
        st.caption("Nothing is sent until you approve. You can edit the fields first.")
        if tool_name == "send_email":
            original = email_fields(args.get("to", []), args.get("subject", ""), args.get("body", ""))
            edited = email_fields(
                st.text_input("To (comma separated)", ", ".join(original["to"]), key=f"to_{number}"),
                st.text_input("Subject", original["subject"], key=f"subject_{number}"),
                st.text_area("Body", original["body"], height=220, key=f"body_{number}"),
            )
        else:
            original = event_fields(args.get("title", ""), args.get("start_time", ""), args.get("end_time", ""), args.get("attendees", []))
            edited = event_fields(
                st.text_input("Title", original["title"], key=f"title_{number}"),
                st.text_input("Start (ISO 8601 with timezone)", original["start_time"], key=f"start_{number}"),
                st.text_input("End (ISO 8601 with timezone)", original["end_time"], key=f"end_{number}"),
                st.text_input("Attendees (comma separated)", ", ".join(original["attendees"]), key=f"attendees_{number}"),
            )

        approve_column, reject_column = st.columns(2)
        approved = approve_column.button("Approve", type="primary", width="stretch", key=f"approve_{number}")
        rejected = reject_column.button("Reject", width="stretch", key=f"reject_{number}")

    if approved or rejected:
        if rejected:
            decision, note = {"decision": "reject"}, f"Rejected {tool_name}."
        elif edited == original:
            decision, note = {"decision": "approve"}, f"Approved {tool_name}."
        else:
            decision, note = {"decision": "edit", "args": edited}, f"Approved {tool_name} with edits."
        # clear first so a second click does nothing
        st.session_state.pending_action = None
        st.session_state.chat.append({"role": "user", "text": note})
        with st.spinner("Working..."):
            run_graph(Command(resume=decision))
        st.rerun()


def email_fields(to, subject: str, body: str) -> dict:
    """Put email fields in the shape send_email expects.

    Args:
        to: Recipients as a comma-separated string or a list.
        subject: Email subject.
        body: Email body.

    Returns:
        Dict with to, subject and body.
    """
    return {"to": split_emails(to), "subject": subject, "body": body}


def event_fields(title: str, start_time: str, end_time: str, attendees) -> dict:
    """Put event fields in the shape create_event expects.

    Args:
        title: Event title.
        start_time: Start time in ISO 8601.
        end_time: End time in ISO 8601.
        attendees: Attendees as a comma-separated string or a list.

    Returns:
        Dict with title, start_time, end_time and attendees.
    """
    return {"title": title, "start_time": start_time, "end_time": end_time, "attendees": split_emails(attendees)}


def split_emails(value) -> list[str]:
    """Turn a comma-separated string or a list into a clean list of addresses.

    Args:
        value: A comma-separated string or a list of addresses.

    Returns:
        List of trimmed, non-empty addresses.
    """
    items = value.split(",") if isinstance(value, str) else value
    return [item.strip() for item in items if item.strip()]


def show_sidebar() -> None:
    """Draw the sidebar with allowed recipients and the New conversation button."""
    with st.sidebar:
        st.header("Workspace Ops Agent")
        st.write("Reads Google Sheets, sends Gmail and creates Calendar events. Every email and event needs your approval.")
        st.subheader("Allowed recipients")
        allowed = sorted(read_list_from_env("ALLOWED_EMAILS")) + [f"*@{domain}" for domain in sorted(read_list_from_env("ALLOWED_EMAIL_DOMAINS"))]
        st.write("\n".join(f"- {item}" for item in allowed) if allowed else "None set: all writes are blocked.")
        if st.button("New conversation", width="stretch"):
            start_new_conversation()
            st.rerun()


if "graph" not in st.session_state:
    start_new_conversation()

show_sidebar()
st.title("Workspace Ops Agent")
show_chat()

if st.session_state.pending_action:
    show_approval_card(st.session_state.pending_action)
    st.chat_input("Approve or reject the action above first", disabled=True)
elif text := st.chat_input("Ask me to read the sheet, send an email or set up a meeting"):
    st.session_state.chat.append({"role": "user", "text": text})
    with st.spinner("Working..."):
        run_graph({"messages": [HumanMessage(text)], "tool_calls_used": 0, "bad_input_tries": 0, "stop_reason": None})
    st.rerun()
