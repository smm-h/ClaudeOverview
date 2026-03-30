"""Format transcript messages for TUI display."""

from __future__ import annotations

from rich.text import Text


def format_message_line(data: dict) -> Text:
    """Format a single JSONL message as a one-line Rich Text for the list view.

    User messages: cyan
    Assistant text: green
    Tool calls: collapsed to one line like "[Tool: Read] /path/to/file.py"
    Summary/system messages: dim italic
    """
    msg_type = data.get("type") or ""
    message = data.get("message") or {}

    if msg_type == "user":
        content = message.get("content") or ""
        if isinstance(content, str):
            preview = content[:120].replace("\n", " ")
        elif isinstance(content, list):
            # Extract text from content blocks
            parts = []
            for block in content:
                if isinstance(block, dict) and block.get("type") == "text":
                    parts.append(block.get("text") or "")
                elif isinstance(block, str):
                    parts.append(block)
            preview = " ".join(parts)[:120].replace("\n", " ")
        else:
            preview = str(content)[:120]
        return Text(f"[user] {preview}", style="cyan")

    if msg_type == "assistant":
        content = message.get("content") or []
        if isinstance(content, list):
            parts = _extract_assistant_parts(content)
            if not parts:
                return Text("[assistant] (empty)", style="dim")
            preview = " | ".join(parts)[:150]
            return Text(f"[assistant] {preview}", style="green")
        return Text(f"[assistant] {str(content)[:100]}", style="green")

    if msg_type == "summary":
        summary = data.get("summary") or ""
        if isinstance(summary, str):
            preview = summary[:100].replace("\n", " ")
        else:
            preview = str(summary)[:100]
        return Text(f"[summary] {preview}", style="dim italic")

    # Other types: file-history-snapshot, queue-operation, etc.
    return Text(f"[{msg_type}]", style="dim")


def _extract_assistant_parts(content: list) -> list[str]:
    """Extract display-friendly parts from an assistant content block list."""
    parts = []
    for block in content:
        if not isinstance(block, dict):
            continue
        btype = block.get("type") or ""
        if btype == "text":
            text = (block.get("text") or "")[:100].replace("\n", " ")
            parts.append(text)
        elif btype == "tool_use":
            name = block.get("name") or "?"
            inp = block.get("input") or {}
            # Show tool name + first relevant arg for quick context
            detail = ""
            if "file_path" in inp:
                detail = f" {inp['file_path']}"
            elif "command" in inp:
                detail = f" {str(inp['command'])[:60]}"
            elif "pattern" in inp:
                detail = f" {inp['pattern']}"
            elif "query" in inp:
                detail = f" {str(inp['query'])[:60]}"
            parts.append(f"[Tool: {name}]{detail}")
        elif btype == "thinking":
            parts.append("[thinking...]")
    return parts


def format_message_expanded(data: dict) -> Text:
    """Format a fully expanded message with all details."""
    msg_type = data.get("type") or ""
    message = data.get("message") or {}

    parts: list[str] = []

    # Header line with type and timestamp
    timestamp = data.get("timestamp") or ""
    parts.append(f"--- {msg_type} [{timestamp}] ---\n")

    if msg_type == "user":
        _format_user_expanded(message, parts)
    elif msg_type == "assistant":
        _format_assistant_expanded(message, parts)
    elif msg_type == "summary":
        parts.append(str(data.get("summary") or ""))
        parts.append("\n")

    return Text("".join(parts))


def _format_user_expanded(message: dict, parts: list[str]) -> None:
    """Append expanded user message content to parts."""
    content = message.get("content") or ""
    if isinstance(content, str):
        parts.append(content)
    elif isinstance(content, list):
        for block in content:
            if isinstance(block, dict) and block.get("type") == "text":
                parts.append(block.get("text") or "")
            elif isinstance(block, str):
                parts.append(block)
    parts.append("\n")


def _format_assistant_expanded(message: dict, parts: list[str]) -> None:
    """Append expanded assistant message content to parts."""
    content = message.get("content") or []
    if isinstance(content, list):
        for block in content:
            if not isinstance(block, dict):
                continue
            btype = block.get("type") or ""
            if btype == "text":
                parts.append(block.get("text") or "")
                parts.append("\n")
            elif btype == "tool_use":
                name = block.get("name") or "?"
                inp = block.get("input") or {}
                parts.append(f"\n[Tool: {name}]\n")
                for k, v in inp.items():
                    val_str = str(v)
                    if len(val_str) > 200:
                        val_str = val_str[:200] + "..."
                    parts.append(f"  {k}: {val_str}\n")
            elif btype == "thinking":
                text = block.get("thinking") or ""
                parts.append(f"\n[thinking]\n{text[:500]}\n")

    # Token usage if available
    usage = message.get("usage") or {}
    if usage:
        inp_tok = usage.get("input_tokens") or 0
        out_tok = usage.get("output_tokens") or 0
        parts.append(f"\nTokens: {inp_tok} in / {out_tok} out\n")
