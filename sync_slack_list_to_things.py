#!/usr/bin/env python3
"""Sync items from a Slack List into Things3.

Requirements:
- macOS with Things3 installed.
- A Slack token with lists:read scope.
"""

from __future__ import annotations

import argparse
import getpass
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlencode
from urllib import error, request

SLACK_API_BASE = "https://slack.com/api"

STATUS_FIELD_KEYS = {"status", "state"}
ASSIGNED_FIELD_KEYS = {
    "assignee",
    "assignees",
    "assigned",
    "assigned to",
    "assigned_to",
    "owner",
    "owners",
    "user",
    "users",
}
COMPLETED_FIELD_KEYS = {
    "completed",
    "complete",
    "todo_completed",
    "is_completed",
    "done",
}
DEADLINE_FIELD_KEYS = {
    "deadline",
    "due",
    "due date",
    "due_date",
    "duedate",
    "todo_due_date",
}
TITLE_PREFERRED_KEYS = {"title", "name", "task", "todo", "to-do", "rich_text_notes"}
BOOL_TRUE_TOKENS = {"true", "1", "yes", "y", "completed", "done", "checked"}
BOOL_FALSE_TOKENS = {"false", "0", "no", "n", "open", "incomplete", "not completed", "unchecked"}


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Pull Slack List items into Things3 and avoid duplicates via a local state file.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    slack_group = parser.add_argument_group("Slack")
    mapping_group = parser.add_argument_group("Field Mapping And Filters")
    things_group = parser.add_argument_group("Things Target")
    exec_group = parser.add_argument_group("Execution")

    slack_group.add_argument(
        "--slack-token",
        default=os.getenv("SLACK_TOKEN", ""),
        help="Slack bot/user token with lists:read scope. Defaults to $SLACK_TOKEN.",
    )
    slack_group.add_argument(
        "--list-id",
        default=os.getenv("SLACK_LIST_ID", ""),
        help="Slack List ID (example: F12345678). Defaults to $SLACK_LIST_ID.",
    )
    slack_group.add_argument(
        "--team-id",
        default=os.getenv("SLACK_TEAM_ID", ""),
        help=(
            "Optional Slack workspace/team ID (example: T12345678). "
            "Useful for org-ready apps with multi-workspace tokens."
        ),
    )
    mapping_group.add_argument(
        "--title-column",
        default=os.getenv("SLACK_TITLE_COLUMN", ""),
        help=(
            "Column key or column_id to use as task title. "
            "If omitted, first text-like field is used."
        ),
    )
    mapping_group.add_argument(
        "--notes-column",
        default=os.getenv("SLACK_NOTES_COLUMN", ""),
        help="Optional column key or column_id to use as task notes.",
    )
    mapping_group.add_argument(
        "--filter-status",
        default=os.getenv("SLACK_FILTER_STATUS", ""),
        help="Only import items where the status column matches this value (case-insensitive).",
    )
    mapping_group.add_argument(
        "--exclude-status",
        default=os.getenv("SLACK_EXCLUDE_STATUS", ""),
        help="Exclude items where the status column matches this value (case-insensitive).",
    )
    mapping_group.add_argument(
        "--status-column",
        default=os.getenv("SLACK_STATUS_COLUMN", ""),
        help="Status column key or column_id. If omitted, script tries common keys like status/state.",
    )
    mapping_group.add_argument(
        "--filter-completed",
        default=os.getenv("SLACK_FILTER_COMPLETED", ""),
        help=(
            "Only import items where completed is true/false. "
            "Accepted values: true,false,1,0,yes,no,completed,open."
        ),
    )
    mapping_group.add_argument(
        "--completed-column",
        default=os.getenv("SLACK_COMPLETED_COLUMN", ""),
        help=(
            "Completed column key or column_id. "
            "If omitted, script tries common keys like completed/todo_completed."
        ),
    )
    mapping_group.add_argument(
        "--filter-assigned-user",
        default=os.getenv("SLACK_FILTER_ASSIGNED_USER", ""),
        help="Only import items assigned to this user name (case-insensitive contains match).",
    )
    mapping_group.add_argument(
        "--filter-assigned-user-id",
        default=os.getenv("SLACK_FILTER_ASSIGNED_USER_ID", ""),
        help="Only import items assigned to this Slack user ID (for example U12345678).",
    )
    mapping_group.add_argument(
        "--assigned-column",
        default=os.getenv("SLACK_ASSIGNED_COLUMN", ""),
        help="Assigned-to column key or column_id. If omitted, script tries common assignee keys.",
    )
    mapping_group.add_argument(
        "--deadline-column",
        default=os.getenv("SLACK_DEADLINE_COLUMN", ""),
        help=(
            "Deadline/due-date column key or column_id. "
            "If omitted, script tries common keys like due_date/deadline."
        ),
    )
    slack_group.add_argument(
        "--lookup-user-id",
        action="store_true",
        help=(
            "Look up a Slack member ID by email (users.lookupByEmail), print it, and exit. "
            "If token/email are missing, the script will prompt for them."
        ),
    )
    slack_group.add_argument(
        "--lookup-email",
        default=os.getenv("SLACK_LOOKUP_EMAIL", ""),
        help="Email used with --lookup-user-id.",
    )
    mapping_group.add_argument(
        "--debug-filter-fields",
        action="store_true",
        help=(
            "Print resolved status/assignee fields for each Slack item. "
            "Useful to inspect how values are encoded."
        ),
    )
    exec_group.add_argument(
        "--state-file",
        default=os.getenv("SYNC_STATE_FILE", ""),
        help=(
            "Path to state JSON. Defaults to .sync_state/slack_to_things_<LIST_ID>.json "
            "in the script directory."
        ),
    )
    things_group.add_argument(
        "--target-list",
        default=os.getenv("THINGS_TARGET_LIST", "Inbox"),
        help="Things list name, e.g. Inbox/Today/Anytime (ignored if project/area is set).",
    )
    things_group.add_argument(
        "--target-project",
        default=os.getenv("THINGS_TARGET_PROJECT", ""),
        help="Things project name to add tasks to.",
    )
    things_group.add_argument(
        "--target-area",
        default=os.getenv("THINGS_TARGET_AREA", ""),
        help="Things area name to add tasks to.",
    )
    slack_group.add_argument(
        "--include-archived",
        action="store_true",
        help="Include archived Slack List items.",
    )
    exec_group.add_argument(
        "--max-items",
        type=int,
        default=0,
        help="Optional cap for number of Slack items to process in one run.",
    )
    exec_group.add_argument(
        "--delete-missing",
        action=argparse.BooleanOptionalAction,
        default=True,
        help=(
            "Delete previously synced Things to-dos when their Slack item ID no longer "
            "exists in the list response. Use --no-delete-missing to disable."
        ),
    )
    exec_group.add_argument(
        "--dry-run",
        action="store_true",
        help="Print what would be created without writing to Things3 or state.",
    )
    return parser.parse_args()


def fail(message: str) -> None:
    print(f"ERROR: {message}", file=sys.stderr)
    raise SystemExit(1)


def load_state(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {"synced_item_ids": {}}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        fail(f"State file is not valid JSON: {path} ({exc})")


def save_state(path: Path, state: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = path.with_suffix(path.suffix + ".tmp")
    temp_path.write_text(json.dumps(state, indent=2, sort_keys=True), encoding="utf-8")
    temp_path.replace(path)


def slack_api_error(method: str, data: dict[str, Any]) -> str:
    needed = data.get("needed")
    provided = data.get("provided")
    details = f"Slack API error on {method}: {data.get('error', 'unknown_error')}"
    if needed or provided:
        details += f" (needed={needed}, provided={provided})"
    return details


def slack_api_request(
    token: str,
    method: str,
    http_method: str,
    *,
    payload: dict[str, Any] | None = None,
    params: dict[str, Any] | None = None,
) -> dict[str, Any]:
    url = f"{SLACK_API_BASE}/{method}"
    headers = {"Authorization": f"Bearer {token}"}
    body: bytes | None = None

    if params:
        query = urlencode(params)
        if query:
            url = f"{url}?{query}"
    if payload is not None:
        body = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json; charset=utf-8"

    while True:
        req = request.Request(
            url,
            data=body,
            method=http_method,
            headers=headers,
        )
        try:
            with request.urlopen(req, timeout=30) as resp:
                response_body = resp.read().decode("utf-8")
        except error.HTTPError as exc:
            if exc.code == 429:
                retry_after = int(exc.headers.get("Retry-After", "1"))
                time.sleep(retry_after + 1)
                continue
            details = exc.read().decode("utf-8", errors="replace")
            fail(f"Slack HTTP error {exc.code}: {details}")
        except error.URLError as exc:
            fail(f"Slack request failed: {exc}")

        data = json.loads(response_body)
        if data.get("ok"):
            return data

        if data.get("error") == "ratelimited":
            time.sleep(2)
            continue

        fail(slack_api_error(method, data))


def slack_api_call(token: str, method: str, payload: dict[str, Any]) -> dict[str, Any]:
    return slack_api_request(token, method, "POST", payload=payload)


def slack_api_get(token: str, method: str, params: dict[str, Any]) -> dict[str, Any]:
    return slack_api_request(token, method, "GET", params=params)


def prompt_if_missing_token(token: str) -> str:
    cleaned = token.strip()
    if cleaned:
        return cleaned
    entered = getpass.getpass("Enter Slack token: ").strip()
    if not entered:
        fail("Missing Slack token.")
    return entered


def prompt_if_missing_email(email: str) -> str:
    cleaned = email.strip()
    if cleaned:
        return cleaned
    entered = input("Enter email to look up Slack member ID: ").strip()
    if not entered:
        fail("Missing email for lookup.")
    return entered


def lookup_user_id_by_email(token: str, email: str) -> str:
    data = slack_api_get(token, "users.lookupByEmail", {"email": email})
    user_id = str(data.get("user", {}).get("id", "")).strip()
    if not user_id:
        fail("Lookup succeeded but no user ID was returned.")
    return user_id


def iter_slack_list_items(
    token: str,
    list_id: str,
    team_id: str,
    include_archived: bool,
    max_items: int,
) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    cursor = ""

    while True:
        payload: dict[str, Any] = {"list_id": list_id, "limit": 200}
        if team_id:
            payload["team_id"] = team_id
        if cursor:
            payload["cursor"] = cursor
        if include_archived:
            payload["archived"] = True

        data = slack_api_call(token, "slackLists.items.list", payload)
        batch = data.get("items", [])

        for item in batch:
            items.append(item)
            if max_items and len(items) >= max_items:
                return items

        cursor = data.get("response_metadata", {}).get("next_cursor", "")
        if not cursor:
            return items


def flatten_rich_text(node: Any) -> str:
    if isinstance(node, list):
        return "".join(flatten_rich_text(part) for part in node)
    if not isinstance(node, dict):
        return ""

    node_type = node.get("type", "")
    if node_type == "text":
        return str(node.get("text", ""))
    if node_type == "emoji":
        name = str(node.get("name", ""))
        return f":{name}:" if name else ""
    if node_type == "link":
        return str(node.get("url") or node.get("text") or "")
    if node_type in {"rich_text_quote", "rich_text_section", "rich_text_preformatted", "rich_text_list", "rich_text_list_item", "rich_text"}:
        return flatten_rich_text(node.get("elements", []))

    if "elements" in node:
        return flatten_rich_text(node.get("elements", []))

    return ""


def stringify_field_value(field: dict[str, Any]) -> str:
    if isinstance(field.get("text"), str) and field["text"].strip():
        return field["text"].strip()

    if "rich_text" in field:
        rich = flatten_rich_text(field.get("rich_text"))
        if rich.strip():
            return rich.strip()

    value = field.get("value")
    if isinstance(value, str):
        raw = value.strip()
        if raw:
            try:
                decoded = json.loads(raw)
            except json.JSONDecodeError:
                return raw
            flattened = flatten_rich_text(decoded)
            return flattened.strip() or raw
    if isinstance(value, (int, float, bool)):
        return str(value)

    for key in (
        "number",
        "select",
        "date",
        "user",
        "channel",
        "attachment",
        "email",
        "phone",
        "rating",
        "timestamp",
    ):
        values = field.get(key)
        if isinstance(values, list) and values:
            return ", ".join(str(v) for v in values)

    links = field.get("link")
    if isinstance(links, list) and links:
        url_values = []
        for link in links:
            if isinstance(link, dict):
                if link.get("displayName"):
                    url_values.append(str(link["displayName"]))
                elif link.get("originalUrl"):
                    url_values.append(str(link["originalUrl"]))
        if url_values:
            return ", ".join(url_values)

    return ""


def field_matches(field: dict[str, Any], column_hint: str) -> bool:
    hint = column_hint.strip().lower()
    if not hint:
        return False
    candidates = [field.get("column_id"), field.get("key")]
    return any(str(c).lower() == hint for c in candidates if c)


def find_field(fields: list[dict[str, Any]], column_hint: str) -> dict[str, Any] | None:
    for field in fields:
        if field_matches(field, column_hint):
            return field
    return None


def normalize_text(value: Any) -> str:
    return " ".join(str(value).strip().lower().split())


def choose_field_by_keys(fields: list[dict[str, Any]], keys: set[str]) -> dict[str, Any] | None:
    for field in fields:
        key = normalize_text(field.get("key", ""))
        if key in keys:
            return field
    for field in fields:
        key = normalize_text(field.get("key", ""))
        if any(k in key for k in keys):
            return field
    return None


def collect_string_values(node: Any, out: set[str]) -> None:
    if isinstance(node, str):
        stripped = node.strip()
        if stripped:
            out.add(stripped)
        return
    if isinstance(node, (int, float, bool)):
        out.add(str(node))
        return
    if isinstance(node, list):
        for item in node:
            collect_string_values(item, out)
        return
    if isinstance(node, dict):
        for value in node.values():
            collect_string_values(value, out)


def extract_field_tokens(field: dict[str, Any]) -> set[str]:
    raw_values: set[str] = set()
    text_value = stringify_field_value(field)
    if text_value:
        raw_values.add(text_value)
    collect_string_values(field, raw_values)
    return {normalize_text(v) for v in raw_values if normalize_text(v)}


def collect_scalar_values(node: Any, out: list[Any]) -> None:
    if isinstance(node, (str, int, float, bool)):
        out.append(node)
        return
    if isinstance(node, list):
        for item in node:
            collect_scalar_values(item, out)
        return
    if isinstance(node, dict):
        for value in node.values():
            collect_scalar_values(value, out)


def parse_date_from_scalar(value: Any) -> str | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        ts = int(value)
        if ts > 10_000_000_000:
            ts //= 1000
        if 100_000_000 <= ts <= 4_102_444_800:
            return datetime.fromtimestamp(ts, tz=timezone.utc).date().isoformat()
        return None
    if not isinstance(value, str):
        return None

    raw = value.strip()
    if not raw:
        return None

    match = re.search(r"(\d{4}-\d{2}-\d{2})", raw)
    if match:
        try:
            return datetime.strptime(match.group(1), "%Y-%m-%d").date().isoformat()
        except ValueError:
            pass

    if raw.isdigit():
        return parse_date_from_scalar(int(raw))

    for fmt in (
        "%Y/%m/%d",
        "%m/%d/%Y",
        "%d/%m/%Y",
        "%b %d, %Y",
        "%B %d, %Y",
    ):
        try:
            return datetime.strptime(raw, fmt).date().isoformat()
        except ValueError:
            continue

    return None


def parse_bool_from_scalar(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        if int(value) == 1:
            return True
        if int(value) == 0:
            return False
        return None
    if isinstance(value, str):
        normalized = normalize_text(value)
        if normalized in BOOL_TRUE_TOKENS:
            return True
        if normalized in BOOL_FALSE_TOKENS:
            return False
        return None
    if isinstance(value, list):
        for item in value:
            parsed = parse_bool_from_scalar(item)
            if parsed is not None:
                return parsed
        return None
    if isinstance(value, dict):
        for key in ("value", "text", "completed", "is_completed", "checked"):
            if key in value:
                parsed = parse_bool_from_scalar(value[key])
                if parsed is not None:
                    return parsed
    return None


def choose_completed_field(fields: list[dict[str, Any]], completed_column: str) -> dict[str, Any] | None:
    if completed_column:
        return find_field(fields, completed_column)
    return choose_field_by_keys(fields, COMPLETED_FIELD_KEYS)


def extract_completed_value(item: dict[str, Any], completed_column: str) -> bool | None:
    fields = [f for f in item.get("fields", []) if isinstance(f, dict)]
    completed_field = choose_completed_field(fields, completed_column)
    if not completed_field:
        return None

    candidates: list[Any] = []
    for key in ("value", "text", "number", "rich_text"):
        if key in completed_field:
            candidates.append(completed_field.get(key))
    if not candidates:
        collect_scalar_values(completed_field, candidates)

    for candidate in candidates:
        parsed = parse_bool_from_scalar(candidate)
        if parsed is not None:
            return parsed

    tokens = extract_field_tokens(completed_field)
    if any(token in {"true", "completed", "done", "checked", "1"} for token in tokens):
        return True
    if any(token in {"false", "open", "incomplete", "unchecked", "0"} for token in tokens):
        return False

    return None


def choose_deadline_field(fields: list[dict[str, Any]], deadline_column: str) -> dict[str, Any] | None:
    if deadline_column:
        return find_field(fields, deadline_column)
    return choose_field_by_keys(fields, DEADLINE_FIELD_KEYS)


def extract_deadline_date(item: dict[str, Any], deadline_column: str) -> str | None:
    fields = [f for f in item.get("fields", []) if isinstance(f, dict)]
    deadline_field = choose_deadline_field(fields, deadline_column)
    if not deadline_field:
        return None

    candidates: list[Any] = []
    for key in ("text", "value", "date", "timestamp", "number", "rich_text"):
        if key in deadline_field:
            candidates.append(deadline_field.get(key))
    text_value = stringify_field_value(deadline_field)
    if text_value:
        candidates.append(text_value)
    if not candidates:
        collect_scalar_values(deadline_field, candidates)

    seen: set[str] = set()
    for candidate in candidates:
        key = repr(candidate)
        if key in seen:
            continue
        seen.add(key)
        parsed = parse_date_from_scalar(candidate)
        if parsed:
            return parsed

    return None


def deadline_iso_to_epoch_seconds(deadline_iso: str) -> str:
    if not deadline_iso:
        return ""
    try:
        parsed = datetime.strptime(deadline_iso, "%Y-%m-%d")
    except ValueError:
        return ""

    # Use local-noon to avoid day shifts around timezone/DST edges.
    local_noon = parsed.replace(hour=12, minute=0, second=0, microsecond=0)
    return str(int(time.mktime(local_noon.timetuple())))


def status_matches(actual: str, expected: str) -> bool:
    actual_norm = normalize_text(actual)
    expected_norm = normalize_text(expected)
    if not expected_norm:
        return True
    if actual_norm == expected_norm:
        return True
    return actual_norm.startswith(expected_norm + " ")


def item_matches_filters(
    item: dict[str, Any],
    args: argparse.Namespace,
    filter_completed_bool: bool | None,
) -> bool:
    fields = [f for f in item.get("fields", []) if isinstance(f, dict)]

    if filter_completed_bool is not None:
        completed_value = extract_completed_value(item, args.completed_column)
        if completed_value is None:
            return False
        if completed_value != filter_completed_bool:
            return False

    if args.filter_status or args.exclude_status:
        status_field = (
            find_field(fields, args.status_column)
            if args.status_column
            else choose_field_by_keys(fields, STATUS_FIELD_KEYS)
        )
        if not status_field:
            return False
        status_value = stringify_field_value(status_field)
        if args.filter_status and not status_matches(status_value, args.filter_status):
            return False
        if args.exclude_status and status_matches(status_value, args.exclude_status):
            return False

    if args.filter_assigned_user or args.filter_assigned_user_id:
        assigned_field = (
            find_field(fields, args.assigned_column)
            if args.assigned_column
            else choose_field_by_keys(fields, ASSIGNED_FIELD_KEYS)
        )
        if not assigned_field:
            return False

        tokens = extract_field_tokens(assigned_field)
        if args.filter_assigned_user:
            expected_user = normalize_text(args.filter_assigned_user)
            if not any(expected_user in token for token in tokens):
                return False
        if args.filter_assigned_user_id:
            expected_id = normalize_text(args.filter_assigned_user_id)
            if expected_id not in tokens:
                return False

    return True


def inspect_filter_fields(item: dict[str, Any], args: argparse.Namespace) -> str:
    fields = [f for f in item.get("fields", []) if isinstance(f, dict)]

    status_field = (
        find_field(fields, args.status_column)
        if args.status_column
        else choose_field_by_keys(fields, STATUS_FIELD_KEYS)
    )
    assigned_field = (
        find_field(fields, args.assigned_column)
        if args.assigned_column
        else choose_field_by_keys(fields, ASSIGNED_FIELD_KEYS)
    )
    completed_field = (
        find_field(fields, args.completed_column)
        if args.completed_column
        else choose_completed_field(fields, "")
    )

    status_key = str(status_field.get("key", "")) if status_field else "<none>"
    status_column_id = str(status_field.get("column_id", "")) if status_field else "<none>"
    status_value = stringify_field_value(status_field) if status_field else ""

    assigned_key = str(assigned_field.get("key", "")) if assigned_field else "<none>"
    assigned_column_id = str(assigned_field.get("column_id", "")) if assigned_field else "<none>"
    assigned_value = stringify_field_value(assigned_field) if assigned_field else ""
    assigned_tokens = sorted(extract_field_tokens(assigned_field)) if assigned_field else []

    completed_key = str(completed_field.get("key", "")) if completed_field else "<none>"
    completed_column_id = str(completed_field.get("column_id", "")) if completed_field else "<none>"
    completed_value = stringify_field_value(completed_field) if completed_field else ""
    completed_bool = extract_completed_value(item, args.completed_column)

    lines = [
        f"item_id={item.get('id', '')}",
        f"  status: key={status_key!r}, column_id={status_column_id!r}, value={status_value!r}",
        f"  assigned: key={assigned_key!r}, column_id={assigned_column_id!r}, value={assigned_value!r}",
        f"  assigned_tokens={assigned_tokens}",
        f"  completed: key={completed_key!r}, column_id={completed_column_id!r}, value={completed_value!r}, parsed={completed_bool!r}",
    ]
    return "\n".join(lines)


def choose_title_field(fields: list[dict[str, Any]], title_column: str) -> dict[str, Any] | None:
    if title_column:
        return find_field(fields, title_column)

    for field in fields:
        key = str(field.get("key", "")).strip().lower()
        if key in TITLE_PREFERRED_KEYS and stringify_field_value(field):
            return field

    for field in fields:
        if stringify_field_value(field):
            return field

    return None


def build_task_text(
    item: dict[str, Any],
    title_column: str,
    notes_column: str,
) -> tuple[str, str]:
    fields = [f for f in item.get("fields", []) if isinstance(f, dict)]
    title_field = choose_title_field(fields, title_column)

    title = stringify_field_value(title_field) if title_field else ""
    if not title:
        title = f"Slack item {item.get('id', 'unknown')}"

    notes_parts: list[str] = []
    if notes_column:
        notes_field = find_field(fields, notes_column)
        if notes_field:
            notes_value = stringify_field_value(notes_field)
            if notes_value:
                notes_parts.append(notes_value)

    source_meta = [
        f"Imported from Slack list {item.get('list_id', '')}",
        f"Slack item id: {item.get('id', '')}",
    ]
    if item.get("updated_timestamp"):
        source_meta.append(f"Slack updated timestamp: {item['updated_timestamp']}")
    notes_parts.append("\n".join(source_meta))

    return title.strip(), "\n\n".join(part for part in notes_parts if part).strip()


def create_todo_in_things(
    title: str,
    notes: str,
    deadline_epoch_seconds: str,
    target_kind: str,
    target_name: str,
) -> str:
    applescript = r'''
on run argv
    set todoTitle to item 1 of argv
    set todoNotes to item 2 of argv
    set deadlineEpochSeconds to item 3 of argv
    set targetKind to item 4 of argv
    set targetName to item 5 of argv

    tell application "Things3"
        set todoProps to {name:todoTitle, notes:todoNotes}
        if deadlineEpochSeconds is not "" then
            try
                set deadlineDate to (date "January 1, 1970 00:00:00")
                set deadlineDate to deadlineDate + (deadlineEpochSeconds as integer)
                set todoProps to {name:todoTitle, notes:todoNotes, due date:deadlineDate}
            on error errMsg number errNum
                error "Failed to parse deadline epoch " & deadlineEpochSeconds & ": " & errMsg number errNum
            end try
        end if

        if targetKind is "project" then
            set newToDo to make new to do with properties todoProps at beginning of project targetName
        else if targetKind is "area" then
            set newToDo to make new to do with properties todoProps at beginning of area targetName
        else
            if targetName is "" then
                set newToDo to make new to do with properties todoProps
            else
                set newToDo to make new to do with properties todoProps at beginning of list targetName
            end if
        end if
        return id of newToDo
    end tell
end run
'''
    cmd = [
        "osascript",
        "-e",
        applescript,
        "--",
        title,
        notes,
        deadline_epoch_seconds,
        target_kind,
        target_name,
    ]
    try:
        result = subprocess.run(cmd, check=True, capture_output=True, text=True)
    except subprocess.CalledProcessError as exc:
        stderr = exc.stderr.strip() or exc.stdout.strip()
        fail(f"Things3 AppleScript command failed: {stderr}")

    return result.stdout.strip()


def delete_todo_in_things(things_id: str) -> str:
    applescript = r'''
on run argv
    set todoId to item 1 of argv
    tell application "Things3"
        try
            set targetTodo to first to do whose id is todoId
            delete targetTodo
            return "deleted"
        on error errMsg number errNum
            if errNum is -1728 then
                return "not_found"
            else
                error errMsg number errNum
            end if
        end try
    end tell
end run
'''
    cmd = ["osascript", "-e", applescript, "--", things_id]
    try:
        result = subprocess.run(cmd, check=True, capture_output=True, text=True)
    except subprocess.CalledProcessError as exc:
        stderr = exc.stderr.strip() or exc.stdout.strip()
        fail(f"Things3 AppleScript delete failed: {stderr}")
    return result.stdout.strip()


def resolve_target(args: argparse.Namespace) -> tuple[str, str]:
    selected = [bool(args.target_project), bool(args.target_area)]
    if sum(selected) > 1:
        fail("Use only one of --target-project or --target-area.")
    if args.target_project:
        return "project", args.target_project
    if args.target_area:
        return "area", args.target_area
    return "list", args.target_list


def resolve_state_path(args: argparse.Namespace) -> Path:
    if args.state_file:
        return Path(args.state_file).expanduser().resolve()

    script_dir = Path(__file__).resolve().parent
    safe_list_id = args.list_id.replace("/", "_").replace(" ", "_")
    return (script_dir / ".sync_state" / f"slack_to_things_{safe_list_id}.json").resolve()


def main() -> None:
    args = parse_args()

    if args.lookup_user_id:
        token = prompt_if_missing_token(args.slack_token)
        email = prompt_if_missing_email(args.lookup_email)
        user_id = lookup_user_id_by_email(token, email)
        print(f"Slack member ID for {email}: {user_id}")
        return

    if not args.slack_token:
        fail("Missing Slack token. Set --slack-token or $SLACK_TOKEN.")
    if not args.list_id:
        fail("Missing Slack list id. Set --list-id or $SLACK_LIST_ID.")
    if args.delete_missing and args.max_items:
        fail("Cannot use --delete-missing with --max-items because partial reads can cause accidental deletes.")
    filter_completed_bool = None
    if args.filter_completed:
        filter_completed_bool = parse_bool_from_scalar(args.filter_completed)
        if filter_completed_bool is None:
            fail(
                "Invalid --filter-completed value. Use one of: true,false,1,0,yes,no,completed,open."
            )

    target_kind, target_name = resolve_target(args)
    state_path = resolve_state_path(args)
    state = load_state(state_path)
    synced_item_ids = state.setdefault("synced_item_ids", {})

    items = iter_slack_list_items(
        token=args.slack_token,
        list_id=args.list_id,
        team_id=args.team_id,
        include_archived=args.include_archived,
        max_items=args.max_items,
    )
    print(f"Fetched {len(items)} Slack list item(s) from {args.list_id}.")
    current_item_ids = {str(item.get("id", "")) for item in items if item.get("id")}

    created = 0
    skipped = 0
    filtered_out = 0
    deleted = 0
    delete_not_found = 0
    for item in items:
        if args.debug_filter_fields:
            print(inspect_filter_fields(item, args))

        if not item_matches_filters(item, args, filter_completed_bool):
            filtered_out += 1
            continue

        item_id = str(item.get("id", ""))
        if not item_id:
            skipped += 1
            continue

        if item_id in synced_item_ids:
            skipped += 1
            continue

        title, notes = build_task_text(item, args.title_column, args.notes_column)
        deadline_iso = extract_deadline_date(item, args.deadline_column) or ""
        deadline_epoch_seconds = deadline_iso_to_epoch_seconds(deadline_iso)
        if args.dry_run:
            if deadline_iso:
                print(f"[dry-run] would create: {title} (deadline={deadline_iso})")
            else:
                print(f"[dry-run] would create: {title} (deadline=<none>)")
            continue

        things_id = create_todo_in_things(
            title,
            notes,
            deadline_epoch_seconds,
            target_kind,
            target_name,
        )
        synced_item_ids[item_id] = {
            "things_id": things_id,
            "title": title,
            "deadline": deadline_iso,
            "synced_at": int(time.time()),
        }
        created += 1
        print(f"Created Things to-do: {title}")

    if args.delete_missing:
        missing_item_ids = sorted(set(synced_item_ids.keys()) - current_item_ids)
        for missing_item_id in missing_item_ids:
            existing = synced_item_ids.get(missing_item_id, {})
            things_id = str(existing.get("things_id", "")).strip()

            if args.dry_run:
                print(
                    "[dry-run] would delete Things to-do for missing Slack item "
                    f"{missing_item_id} (things_id={things_id or '<unknown>'})"
                )
                continue

            if things_id:
                delete_result = delete_todo_in_things(things_id)
                if delete_result == "not_found":
                    delete_not_found += 1
                else:
                    deleted += 1
            synced_item_ids.pop(missing_item_id, None)

    if not args.dry_run:
        save_state(state_path, state)

    print(
        f"Done. created={created}, skipped={skipped}, filtered_out={filtered_out}, "
        f"deleted={deleted}, delete_not_found={delete_not_found}, total_seen={len(items)}, "
        f"state_file={state_path}"
    )


if __name__ == "__main__":
    main()
