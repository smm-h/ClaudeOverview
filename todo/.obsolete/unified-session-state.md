# Unified Session State

## Context

Session state is fragmented across three systems that have no shared identity or structured metadata:

1. **BetterClaude** indexes Claude Code's JSONL transcripts into a SQLite database. It discovers sessions by scanning `~/.claude-*/projects/<encoded-cwd>/<uuid>.jsonl` files. It has no concept of a "live session" -- only historical transcripts.

2. **super** (`v c`) generates its own `WORK_SESSION_ID` UUID, stores a JSON file at `.supervisor/sessions/<uuid>.json` with branch/repo/timing data, and passes the UUID to Claude as an environment variable. Claude Code never sees this UUID as its own session ID -- it generates a separate internal UUID. The two UUIDs are unrelated.

3. **Claude Code** assigns its own session UUID, writes transcripts to `~/.claude-*/projects/<encoded-cwd>/<session-id>.jsonl`, and writes live process info to `~/.claude-*/sessions/<pid>.json` while running.

Consequences:

- Given a super session, there is no way to find the corresponding Claude transcript without scraping process info or timestamps.
- Given a Claude session UUID, there is no way to find which branch, repo, or Linear issue it was for.
- The pause/resume feature (see `todo/global-pause-resume.md`) needs structured session metadata but has nowhere to store it.
- The analytics pipeline (`scripts/build-db`) can only extract what Claude bakes into the JSONL -- no branch, no Linear issue, no launcher info.
- Hooks receive Claude's `session_id` in their JSON stdin, but have no structured state file to read/write beyond the super session file (which uses a different ID).

## Solution: BetterClaude-Owned Session State

BetterClaude introduces a **unified session state directory** that bridges Claude's internal session ID with structured metadata from any launcher (BetterClaude standalone, super, future tools).

### Core design

| Aspect | Decision |
|--------|----------|
| State directory | `~/.betterclaude/sessions/` |
| File per session | `<claude-session-uuid>.json` |
| UUID source | BetterClaude generates the UUID and passes it to Claude via `--session-id <uuid>` |
| Shared identity | Claude's internal session ID = BetterClaude's state file name = the single UUID |
| Transcript linkage | Given UUID + encoded cwd, the JSONL path is deterministic: `~/.claude-*/projects/<encoded-cwd>/<uuid>.jsonl` |

### Why `~/.betterclaude/sessions/` and not elsewhere

Claude's `~/.claude/projects/` directory is internal, undocumented, and fragile -- cleanup tools can wipe it, and the encoded-path structure is an implementation detail. Per-project directories scatter state and make global enumeration hard. SQLite-only storage is inaccessible to shell hooks without a query tool. A dedicated directory under `~/.betterclaude/` is stable, globally enumerable, and readable by any process.

### How `--session-id` creates the bridge

Claude Code accepts `--session-id <uuid>` (verified in CLI help). When BetterClaude launches Claude with `--session-id <uuid>`:

- Claude uses that UUID as its own session ID internally.
- Claude writes its transcript to `~/.claude-*/projects/<encoded-cwd>/<uuid>.jsonl`.
- Hooks receive `{"session_id": "<uuid>", ...}` on stdin.
- BetterClaude writes its state to `~/.betterclaude/sessions/<uuid>.json`.

One UUID, two files, full bidirectional linkage.

## State File Format

Each session state file is a JSON document at `~/.betterclaude/sessions/<uuid>.json`.

### Schema

```json
{
  "id": "5c6c2fdc-b4db-4df5-8d16-c08227f2ccb0",
  "status": "active",
  "created_at": "2026-03-27T14:30:00+01:00",
  "ended_at": null,

  "launcher": {
    "tool": "super",
    "version": "0.1.0",
    "command": "v c bag:fix-auth"
  },

  "project": {
    "cwd": "/home/m/Work/super/repos/bag/branches/fix-auth/worktree",
    "git_branch": "fix-auth",
    "git_repo": "veliu-bag",
    "repo_shorthand": "bag",
    "worktree_path": "/home/m/Work/super/repos/bag/branches/fix-auth/worktree"
  },

  "external_links": {
    "linear_issue_id": "PDC-142",
    "linear_issue_url": "https://linear.app/veliu/issue/PDC-142",
    "pr_url": null
  },

  "pause_resume": {
    "paused_at": null,
    "terminal": null,
    "geometry": null
  },

  "claude": {
    "profile": "~/.claude-work",
    "resume_flag": null,
    "cli_flags": ["--allow-dangerously-skip-permissions"]
  },

  "tags": {},
  "notes": null
}
```

### Field reference

| Section | Field | Type | Description |
|---------|-------|------|-------------|
| (root) | `id` | string (UUID) | Session UUID, matches the file name and Claude's internal session ID |
| (root) | `status` | string | One of: `active`, `paused`, `ended` |
| (root) | `created_at` | string (ISO 8601) | When the session was created |
| (root) | `ended_at` | string or null | When the session ended (null if active/paused) |
| `launcher` | `tool` | string | What launched the session: `"betterclaude"`, `"super"`, or custom |
| `launcher` | `version` | string or null | Version of the launcher |
| `launcher` | `command` | string or null | The exact command used to launch (for debugging/auditing) |
| `project` | `cwd` | string | Working directory Claude was launched in |
| `project` | `git_branch` | string or null | Git branch at launch time |
| `project` | `git_repo` | string or null | Repository name (e.g., `veliu-bag`) |
| `project` | `repo_shorthand` | string or null | Super's shorthand (e.g., `bag`). Null if not launched via super |
| `project` | `worktree_path` | string or null | Full worktree path if applicable |
| `external_links` | `linear_issue_id` | string or null | Linear issue identifier (e.g., `PDC-142`) |
| `external_links` | `linear_issue_url` | string or null | Linear issue URL |
| `external_links` | `pr_url` | string or null | GitHub PR URL if one exists for the branch |
| `pause_resume` | `paused_at` | string or null | When the session was paused |
| `pause_resume` | `terminal` | string or null | Terminal emulator used (e.g., `ptyxis`) |
| `pause_resume` | `geometry` | object or null | Window geometry: `{x, y, width, height, monitor}` |
| `claude` | `profile` | string or null | Claude profile directory (e.g., `~/.claude-work`) |
| `claude` | `resume_flag` | string or null | The `--resume` value used, if resuming an existing conversation |
| `claude` | `cli_flags` | list of strings | Additional CLI flags passed to Claude |
| `tags` | (any key) | any JSON value | Extensible key-value metadata for custom use |
| (root) | `notes` | string or null | Free-form text (e.g., "investigating flaky test in auth module") |

### Computed transcript path

Not stored in the state file. Given the session UUID and project cwd, the JSONL transcript is at:

```
~/.claude-*/projects/<encoded-cwd>/<uuid>.jsonl
```

Where `<encoded-cwd>` is Claude's internal encoding of the working directory path (forward slashes replaced with URL-encoded segments). This encoding is an implementation detail of Claude Code, so BetterClaude should discover it by scanning `projects/` subdirectories rather than reimplementing the encoding.

## Integration Points

### BetterClaude wrapper (launcher)

BetterClaude is the primary launcher. When launching a Claude session:

1. Generate a UUID.
2. Write `~/.betterclaude/sessions/<uuid>.json` with `status: "active"`, `created_at`, `launcher`, `project` fields populated from the current environment.
3. Launch `claude --session-id <uuid> [other flags]`.
4. On Claude exit: update `status` to `"ended"`, set `ended_at`.
5. On SIGTERM/SIGINT: same as above.

For standalone usage (no super), `launcher.tool` is `"betterclaude"` and `project` fields come from inspecting the cwd's git state.

### super's `v c` integration

super currently:
- Generates its own UUID, stores it at `.supervisor/sessions/<uuid>.json`, passes it as `WORK_SESSION_ID` env var.
- Launches `claude --allow-dangerously-skip-permissions [flags]` without `--session-id`.

With unified session state, super would:

1. Call BetterClaude's session creation API (or a shared library function) to generate the UUID and create the state file at `~/.betterclaude/sessions/<uuid>.json`.
2. Populate `launcher.tool = "super"`, plus all project/branch/Linear data it already has.
3. Pass `--session-id <uuid>` to the `claude` command.
4. Continue storing its own `.supervisor/sessions/<uuid>.json` file for super-specific data (branch switching history, event log references). The two files use the same UUID, so cross-referencing is trivial.
5. Optionally stop using `WORK_SESSION_ID` as the identity bridge -- hooks can read `session_id` from Claude's stdin JSON and find the BetterClaude state file directly. However, `WORK_SESSION_ID` can remain for backward compatibility with existing super hooks that depend on it, at least during the transition.

Migration path: super continues to work as-is. Adding `--session-id` to the `claude` command in `cmd_c()` is a one-line change. Writing the BetterClaude state file is a function call. The two systems co-exist without conflict because they use separate directories.

### Hooks

Claude Code hooks receive JSON on stdin with a `session_id` field. With `--session-id`, this is the BetterClaude-generated UUID. Hooks can:

- **Read** the state file to get branch, repo, Linear issue, tags -- anything the launcher wrote.
- **Write** to the state file to record runtime metadata (e.g., a PostToolUse hook tracking edited files, or updating `tags` with progress markers).

Example: a PostToolUse hook that logs the last file edited:

```bash
#!/usr/bin/env bash
SESSION_ID=$(jq -r '.session_id' < /dev/stdin)
STATE_FILE="$HOME/.betterclaude/sessions/$SESSION_ID.json"
[ -f "$STATE_FILE" ] || exit 0
# Update tags.last_edited (using a tmp + mv pattern for atomicity)
jq --arg ts "$(date -Iseconds)" '.tags.last_activity = $ts' "$STATE_FILE" > "$STATE_FILE.tmp" \
  && mv "$STATE_FILE.tmp" "$STATE_FILE"
exit 0
```

Concurrency note: hooks run sequentially per-session in Claude Code (one tool call at a time), so concurrent writes to the state file are not a concern within a single session. Multiple sessions writing to different files is inherently safe.

### Analytics pipeline (`scripts/build-db`)

The `build-db` script currently extracts data from JSONL files only. With session state files available:

1. After building the messages/commands tables, scan `~/.betterclaude/sessions/*.json`.
2. For each state file, match the session UUID to rows in the database.
3. Enrich database rows with structured metadata: branch name, repo name, Linear issue ID, launcher tool, tags.
4. Store this in new columns on the existing tables or a new `sessions` table.

This replaces the need to scrape branch/project info from JSONL content, which is unreliable and incomplete.

### Pause/resume

The `global-pause-resume.md` TODO currently proposes storing pause state in `data/pause-state.json` as a flat list of instances. With unified session state:

- Each session's `pause_resume` section stores its own geometry and terminal info.
- The pause flow reads all `~/.betterclaude/sessions/*.json` files with `status: "active"`, saves geometry into each, sets `status: "paused"`.
- The resume flow reads all files with `status: "paused"`, reopens terminals, sets `status: "active"`.
- No separate `data/pause-state.json` needed -- the session state files are the source of truth.

This is a cleaner design: each session owns its own pause state, and partial resumes (resuming some sessions but not others) are naturally supported.

## Alternatives Considered

| Approach | Description | Why rejected |
|----------|-------------|--------------|
| **A: Co-locate in `~/.claude/projects/`** | Store state files alongside Claude's JSONL transcripts | Claude's internal directory structure is undocumented and unstable. Cleanup tools (e.g., `/clear` command) may wipe it. The encoded-path scheme is an implementation detail. Coupling to it creates a fragile dependency. |
| **B: Per-project directory** | Store state in each project's directory (e.g., `.betterclaude-session.json` in the project root) | Scattered across the filesystem. Hard to enumerate all sessions globally. Pollutes project directories. Doesn't work well for projects that aren't git repos. |
| **C: SQLite only** | Store all session state in the existing `data/claude.db` database | Not accessible to hooks and scripts without importing Python + sqlite3. The state file must be readable and writable by bash hooks, jq one-liners, and any tool -- JSON files are universally accessible. Also creates tight coupling between the database schema and the hook contract. |
| **D: Keep separate UUIDs** | Let super and Claude keep separate UUIDs, store a mapping table | Adds indirection. Every consumer must resolve the mapping. The `--session-id` flag exists precisely to avoid this. Using a single UUID is simpler, more reliable, and eliminates an entire class of "which ID?" bugs. |

## Files and Directories That Would Change

| Path | Change |
|------|--------|
| `~/.betterclaude/sessions/` | New directory: session state JSON files |
| `src/claude_timeline/session_state.py` (or similar) | New module: create/read/update/end session state files |
| `scripts/build-db` | Modify: enrich database with session state metadata |
| `pyproject.toml` | No new dependencies expected (stdlib json, pathlib, uuid) |
| `CLAUDE.md` | Document the session state system and directory |

If super integrates:

| Path | Change |
|------|--------|
| `~/Work/super/src/supervisor/commands/c.py` | Add `--session-id <uuid>` to the `claude` command. Call BetterClaude's session state creation. |
| `~/Work/super/src/supervisor/session.py` | Optionally delegate UUID generation to BetterClaude, or write to both `.supervisor/sessions/` and `~/.betterclaude/sessions/` using the same UUID. |
| `~/Work/super/scripts/session-context-hook` | Could read `~/.betterclaude/sessions/<uuid>.json` instead of (or in addition to) `.supervisor/sessions/`. |

If pause/resume integrates:

| Path | Change |
|------|--------|
| `src/pause_resume/registry.py` | Modify: read/write `pause_resume` section of session state files instead of a separate `data/pause-state.json`. |
| `src/pause_resume/discovery.py` | Modify: enumerate `~/.betterclaude/sessions/*.json` with `status: "active"` as an additional discovery source alongside Claude's `sessions/<pid>.json`. |

## Effort Estimate

| Component | Effort | Notes |
|-----------|--------|-------|
| Session state module (create/read/update/end) | Low | ~80 lines. JSON read/write with atomic tmpfile+rename, dataclass or TypedDict for schema. |
| BetterClaude launcher integration | Low-Medium | Depends on how BetterClaude's launcher is structured (not yet built). The session state creation is a function call before launching `claude`. |
| `build-db` enrichment | Low | Scan `~/.betterclaude/sessions/`, match UUIDs to existing rows, add columns or a new table. |
| super `v c` integration | Low | One-line change to add `--session-id` to the command list in `cmd_c()`. One function call to write the BetterClaude state file. |
| Hook examples/templates | Low | Shell scripts that read/write the state file via `jq`. |
| Pause/resume refactor to use session state | Medium | Replaces the proposed `data/pause-state.json` with per-session state. Changes the pause/resume flow but simplifies it overall. |
| Documentation and CLAUDE.md updates | Low | Describe the directory, the schema, and the integration contract. |
| **Total** | **Low-Medium** | The session state module itself is small (~100 lines). The effort is mostly in integrating it into existing and planned systems, each of which is incremental. |

## Open Questions

- **Should super depend on BetterClaude as a library?** Or should the session state module be extracted into a tiny shared package? Or should super just write the JSON file directly (no dependency, just a shared schema)?
- **Should the state file include a `version` field?** Useful if the schema evolves, but may be premature for a v0 internal tool.
- **Should `WORK_SESSION_ID` be deprecated?** Once hooks can get `session_id` from Claude's stdin JSON, the env var is redundant for hook use. But super's own commands (`v switch`, `v selected`) still read it from the environment. The env var could remain for super-internal use while hooks migrate to the stdin-based ID.
- **Encoding of cwd for transcript path lookup:** Claude's path encoding is undocumented. Should BetterClaude store the transcript path directly in the state file after discovering it, rather than computing it?
