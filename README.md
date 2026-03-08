# Slack List -> Things3 Sync

`sync_slack_list_to_things.py` pulls Slack List items and creates Things3 to-dos.

## What It Does

- Reads Slack List items using `slackLists.items.list`.
- Creates Things3 to-dos via AppleScript.
- Avoids duplicates using a local state file (`.sync_state/...json`).
- By default, deletes previously synced Things3 to-dos if source Slack items are gone (`--delete-missing` enabled by default).

## Requirements

- macOS with Things3 installed.
- Python 3.9+.
- `uv` installed ([docs](https://docs.astral.sh/uv/)).
- Slack token with `lists:read`.

## Setup (uv-managed venv)

```bash
cd /path/to/things3_syncer
uv venv
uv sync
```

Run commands either with activation:

```bash
source .venv/bin/activate
python sync_slack_list_to_things.py --help
```

Or directly with `uv run`:

```bash
uv run python sync_slack_list_to_things.py --help
```

# Common Runs

### Minimal run

```bash
uv run python sync_slack_list_to_things.py \
  --slack-token "$SLACK_TOKEN" \
  --list-id "FXXX" \
  --team-id "TXXX"
```

### Dry run + open items + assigned to specific user + deadline mapping

```bash
uv run python sync_slack_list_to_things.py \
  --slack-token "$SLACK_TOKEN" \
  --list-id "FXXX" \
  --team-id "TXXX" \
  --filter-completed false \
  --filter-assigned-user-id "UXXX" \
  --deadline-column "todo_due_date" \
  --dry-run
```

### Default behavior includes deletion reconcile (preview first)

```bash
uv run python sync_slack_list_to_things.py \
  --slack-token "$SLACK_TOKEN" \
  --list-id "FXXX" \
  --team-id "TXXX" \
  --filter-completed false \
  --filter-assigned-user-id "UXXX" \
  --dry-run
```

Remove `--dry-run` to apply.

### Disable deletion reconcile

```bash
uv run python sync_slack_list_to_things.py \
  --slack-token "$SLACK_TOKEN" \
  --list-id "FXXX" \
  --team-id "TXXX" \
  --no-delete-missing
```

## Argument Reference

### Slack

- `--slack-token`: Slack token (or set `SLACK_TOKEN`).
- `--list-id`: Slack List ID `F...` (or `SLACK_LIST_ID`).
- `--team-id`: Slack Team ID `T...` (or `SLACK_TEAM_ID`).
- `--include-archived`: Include archived Slack items.
- `--lookup-user-id`: Lookup Slack member ID by email and exit.
- `--lookup-email`: Email for `--lookup-user-id`.

### Field Mapping And Filters

- `--title-column`: Column key/id used as Things title.
- `--notes-column`: Column key/id used as Things notes.
- `--deadline-column`: Column key/id used for Things deadline.
- `--completed-column`: Column key/id for completion state.
- `--assigned-column`: Column key/id for assignee.
- `--status-column`: Column key/id for status.
- `--filter-completed {true|false|open|completed|...}`: include only matching completion state.
- `--filter-assigned-user`: match assignee by name substring (case-insensitive).
- `--filter-assigned-user-id`: match assignee by Slack user ID.
- `--filter-status`: include only status value.
- `--exclude-status`: exclude status value.
- `--debug-filter-fields`: print parsed status/assignee/completed fields per item.

### Things Target

- `--target-list`: Things list destination (default `Inbox`).
- `--target-project`: Destination project (mutually exclusive with area).
- `--target-area`: Destination area (mutually exclusive with project).

### Execution

- `--dry-run`: Preview only, no writes.
- `--state-file`: Custom state file path.
- `--max-items`: Process only first N fetched items.
- `--delete-missing` / `--no-delete-missing`: enable/disable deletion reconcile (default: enabled).

Safety rule:

- `--delete-missing` (default on) cannot be used with `--max-items`.
- If you need `--max-items`, add `--no-delete-missing`.

## State File

Default:

- `./.sync_state/slack_to_things_<LIST_ID>.json`

Use `--state-file` to override.

## Slack Setup

1. Create app: [api.slack.com/apps](https://api.slack.com/apps)
2. Add scope `lists:read`
3. Install/reinstall app to workspace
4. Copy token (`xoxb-...` or user token)

## IDs You Need

### How to find List ID and Team ID

1. Open the Slack List in your browser.
2. Copy the URL. It looks like:
   - `https://XXX.slack.com/lists/TXXX/FXXX`
3. Extract:
   - Team ID: the `T...` segment (workspace/team)
   - List ID: the `F...` segment (the list itself)

Use in script:

- Required: `--list-id FXXX`
- Recommended: `--team-id TXXX`

Quick API check:

```bash
curl -sS -X POST https://slack.com/api/slackLists.items.list \
  -H "Authorization: Bearer $SLACK_TOKEN" \
  -H "Content-Type: application/json; charset=utf-8" \
  -d '{"list_id":"FXXX","team_id":"TXXX","limit":1}'
```

## Get Slack User ID (curl commands)

### 1) Verify token identity

```bash
curl -sS -H "Authorization: Bearer $SLACK_TOKEN" https://slack.com/api/auth.test
```

This returns token identity (often bot/app user for bot tokens).

### 2) Look up member ID by email

```bash
curl -sS -G https://slack.com/api/users.lookupByEmail \
  -H "Authorization: Bearer $SLACK_TOKEN" \
  --data-urlencode "email=you@XXX.com"
```

Read `user.id` from response.

If you get `missing_scope`, add scopes and reinstall app:

- `users:read.email`
- `users:read` (recommended)

## Automation Permission

First run may prompt macOS automation permission to control Things3.
If denied accidentally, reset and retry:

```bash
tccutil reset AppleEvents com.apple.Terminal
```

(or reset iTerm2 bundle id if you use iTerm).
