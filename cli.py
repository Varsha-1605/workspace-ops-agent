import uuid

from langchain_core.messages import HumanMessage
from langgraph.types import Command

from workspace_agent.graph import build_graph
from workspace_agent.logging_setup import setup_logging


def main() -> None:
    """Run the terminal chat, asking for approval before every write."""
    setup_logging()
    graph = build_graph()
    config = {"configurable": {"thread_id": str(uuid.uuid4())}}
    print("Workspace Ops Agent. Type 'quit' to exit.")

    while True:
        text = input("\nYou: ").strip()
        if text.lower() in {"quit", "exit"}:
            break
        if not text:
            continue

        graph_input = {"messages": [HumanMessage(text)], "tool_calls_used": 0, "bad_input_tries": 0, "stop_reason": None}
        while True:
            result = graph.invoke(graph_input, config)
            pending = result.get("__interrupt__")
            if not pending:
                break
            graph_input = Command(resume=ask_for_approval(pending[0].value))

        print(f"\nAgent: {result['messages'][-1].content}")


def ask_for_approval(action: dict) -> dict:
    """Show a paused action and ask the user to approve, edit or reject it.

    Args:
        action: The paused action: tool name and its arguments.

    Returns:
        The decision, with edited arguments when the user chose edit.
    """
    print("\n--- Approval needed ---")
    print(f"Action: {action['tool']}")
    for name, value in action["args"].items():
        print(f"  {name}: {value}")

    while True:
        choice = input("Approve (a), edit (e) or reject (r)? ").strip().lower()
        if choice == "a":
            return {"decision": "approve"}
        if choice == "r":
            return {"decision": "reject"}
        if choice == "e":
            return {"decision": "edit", "args": edit_args(action["args"])}


def edit_args(args: dict) -> dict:
    """Let the user change each field of a paused action.

    Args:
        args: The action's current arguments.

    Returns:
        The arguments with the user's changes.
    """
    print("Press Enter to keep a value. Separate list items with commas.")
    edited = dict(args)
    for name, value in args.items():
        new_value = input(f"  {name} [{value}]: ").strip()
        if not new_value:
            continue
        edited[name] = [item.strip() for item in new_value.split(",")] if isinstance(value, list) else new_value
    return edited


if __name__ == "__main__":
    main()
