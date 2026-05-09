# `v c` Claude Code CLI Integration

Leverage Claude Code CLI flags and plugin system to make `v c` sessions smarter, more traceable, and per-branch configurable. Currently `v c` uses only `--allow-dangerously-skip-permissions`, `--append-system-prompt-file`, `--resume`, and `--continue`. Many more flags are available.

## Priority Summary

| # | Feature | Priority | Effort | Dependencies |
|---|---------|----------|--------|--------------|
| 1 | `--session-id` shared UUID | High | Trivial (1 line) | None |
| 2 | `--name` branch label | High | Trivial (1 line) | None |
| 3 | `--settings` dynamic config | High | Medium (new builder function) | None, but benefits from context-injection-consolidation |
| 4 | `--agent` named agent | Medium-High | Low-Medium (agent file + flag) | None |
| 5 | `--effort` per branch type | Medium | Low (1 line + metadata) | #3 (can use `--settings` or standalone) |
| 6 | `--plugin-dir` for BetterClaude | Medium | Low (1 line if plugin exists) | BetterClaude plugin packaging |
| 7 | `--fork-session` exposure | Low-Medium | Low (new CLI flag) | #1 (needs shared session ID) |
| 8 | `--debug-file` troubleshooting | Low-Medium | Low (1 line + path logic) | None |
| 9 | `--tools` restricted sessions | Low | Low (1 flag) | None |

## Detailed Items

### 1. `--session-id` -- shared UUID (High)

**What**: Pass super's generated UUID to Claude via `--session-id <uuid>` so both systems share a single session identity.

**Problem**: Currently super generates a UUIDv4 in `create_session()` (`src/supervisor/session.py:41`) and Claude Code generates its own independent session ID. There is no link between them.

**With a shared UUID**:
- Given a super session, find Claude's transcript at `~/.claude/projects/<encoded-cwd>/<uuid>.jsonl`
- Hooks receive the same UUID via stdin JSON `session_id` field -- no need to cross-reference `WORK_SESSION_ID` env var with Claude's own session ID
- `claude --resume <super-session-id>` works directly (no need to find Claude's ID first)
- BetterClaude's proposed session state file (`~/.betterclaude/sessions/<uuid>.json`) uses the same ID

**Implementation**: One-line addition in `cmd_c()` after `session_id = session["id"]`:

```python
cmd = ["claude", "--allow-dangerously-skip-permissions", "--session-id", session_id]
```

**Risk**: UUIDv4 collision is astronomically unlikely. The only real risk is matching an existing Claude session file on disk, which would resume that session instead of starting fresh. A defensive check of `~/.claude/projects/` before using the ID eliminates even that. In practice, the risk is negligible.

**Files**: `src/supervisor/commands/c.py` (1 line)

### 2. `--name` -- branch label (High)

**What**: Pass `--name <repo>:<branch>` so sessions are labeled in Claude's `/resume` picker and terminal title.

**Problem**: When using `/resume` or `claude --resume`, sessions are listed by anonymous ID. With multiple active branches, identifying which session belongs to which branch requires reading transcripts.

**Implementation**: One-line addition to `cmd` construction:

```python
if qualified:
    cmd += ["--name", qualified]
elif super_mode:
    cmd += ["--name", "super"]
```

**Benefit**: Sessions become instantly identifiable. The `/resume` picker shows `bag:fix-auth` instead of a UUID. Terminal title updates with the branch name.

**Files**: `src/supervisor/commands/c.py` (3 lines)

### 3. `--settings` -- dynamic per-branch config (High)

**What**: Build a JSON settings blob per branch/repo and pass it via `--settings <json>`. This enables dynamic configuration that goes beyond system prompt injection.

**Problem**: Currently `v c` can only inject a system prompt file. It cannot configure permissions, hooks, MCP servers, environment variables, effort level, or model selection per branch. All of those are static in `.claude/settings.local.json`.

**Configurable dimensions**:

| Setting | Use case | Example |
|---------|----------|---------|
| `systemPromptFile` | Replace `--append-system-prompt-file` | Context file path |
| `env` | Per-branch env vars | Database URLs, feature flags |
| `mcpServers` | Repo-specific MCP servers | Supabase MCP for `bag`, different servers for `infra` |
| `hooks` | Branch-specific hooks | Stricter guards on production-adjacent branches |
| `effortLevel` | Per-branch effort | `"high"` for complex features, `"medium"` for fixes |
| `model` | Per-branch model | Specific model for cost-sensitive branches |
| `permissions` | Tool restrictions | Read-only for audit branches |

**Implementation**: New function `build_session_settings()` in `c.py` or a dedicated module:

```python
def build_session_settings(repo: str, branch: str) -> dict:
    """Build dynamic settings based on branch/repo metadata."""
    settings = {}
    # Start with env vars
    settings["env"] = {"WORK_SESSION_ID": session_id}
    # Add repo-specific MCP servers
    # Add branch-specific effort
    # etc.
    return settings
```

Pass via `cmd += ["--settings", json.dumps(settings)]`.

**Merge behavior**: `--settings` merges with existing settings using the priority chain: CLI flags > `--settings` > `.claude/settings.local.json` > `.claude/settings.json` > user-level settings. This is additive -- it does not replace static settings.

**Relationship to context-injection-consolidation**: The `context-injection-consolidation.md` TODO proposes a `render_session_context()` function that writes a unified context file. `--settings` can reference that file via `systemPromptFile`, or the two can work together: `--settings` for structured config, `--append-system-prompt-file` for prose context.

**Files**: `src/supervisor/commands/c.py` (new function + integration), possibly `src/supervisor/settings.py` (new module)
**Effort**: Medium -- the builder function needs branch/repo metadata access and a clear schema.

### 4. `--agent` -- named agent profile (Medium-High)

**What**: Define a `super-worker` agent (in `.claude/agents/super-worker.md` or via inline JSON) that bundles system prompt, tool restrictions, effort level, and other config. Then `v c` launches `claude --agent super-worker`.

**Problem**: As more flags accumulate (`--session-id`, `--name`, `--append-system-prompt-file`, `--settings`), the command construction becomes complex. A named agent centralizes the baseline configuration.

**How agents work**: An agent definition (`.md` file in `.claude/agents/` or JSON via `--agents`) specifies:
- System prompt (the `.md` content itself, or `systemPrompt` field)
- Allowed tools
- Effort level
- Model selection
- MCP servers

The user selects an agent at launch or via `/agent` in-session.

**Trade-off**:

| Approach | Pros | Cons |
|----------|------|------|
| Flag-stacking only | Fully dynamic, no extra files | Long command, duplicated config |
| `--agent` only | Clean launch, centralized | Static -- can't vary per branch |
| `--agent` + `--settings` | Baseline agent + dynamic overrides | Two mechanisms to understand |

**Recommendation**: Use `--agent` for the stable baseline (system prompt skeleton, standard tool set) and `--settings` for per-branch overrides (MCP servers, effort, env vars). This separates "what kind of session" from "which branch's session."

**Files**: `.claude/agents/super-worker.md` (new), `src/supervisor/commands/c.py` (1 flag)

### 5. `--effort` -- per branch type (Medium)

**What**: Set Claude's reasoning effort level based on branch metadata. E.g., high effort for complex features, medium (default) for normal work.

**Implementation options**:
- Standalone flag: `cmd += ["--effort", "high"]`
- Via `--settings`: `settings["effortLevel"] = "high"`
- Via branch metadata: store effort in `issue.json` or `context.toml`

**Override hierarchy**: Users can override mid-session with `/effort` or by saying "ultrathink" in a prompt. The `CLAUDE_CODE_EFFORT_LEVEL` env var overrides everything. So the `v c` setting is a default, not a lock.

**Possible heuristic** (if no explicit metadata):

| Signal | Effort |
|--------|--------|
| Linear priority Urgent/High | `high` |
| Linear label "complex" or "architecture" | `high` |
| Branch name contains "fix" or "hotfix" | `medium` |
| Default | `medium` |

**Files**: `src/supervisor/commands/c.py` (conditional logic + flag)
**Effort**: Low if hardcoded, medium if driven by branch metadata.

### 6. `--plugin-dir` -- BetterClaude integration (Medium)

**What**: If BetterClaude becomes a Claude Code plugin, load it on every session via `--plugin-dir ~/.betterclaude/plugin`.

**Plugin capabilities**: A Claude Code plugin can bundle:
- Skills (custom slash commands, namespaced as `/betterclaude:skill-name`)
- Agents (custom agent profiles)
- Hooks (PreToolUse, PostToolUse, etc.)
- MCP servers
- LSP servers
- Output styles
- User config (prompted at install, secrets in keychain)
- Persistent data directory (`${CLAUDE_PLUGIN_DATA}`)

**Plugin limitations**: Plugin-defined agents CANNOT set `permissionMode`, `hooks`, or `mcpServers`. Those fields are blocked for security.

**BetterClaude's dual role**: BetterClaude works best as both:
- A **wrapper** around `claude` (controls launch, session state, `--session-id`, pre/post hooks)
- A **plugin** loaded into the session (provides in-session skills, agents, output styles)

The wrapper handles pre/post launch orchestration. The plugin extends what happens during the session.

**Implementation**: One-line addition if the plugin directory exists:

```python
bc_plugin = Path.home() / ".betterclaude" / "plugin"
if bc_plugin.is_dir():
    cmd += ["--plugin-dir", str(bc_plugin)]
```

**Files**: `src/supervisor/commands/c.py` (conditional check + flag)
**Dependency**: BetterClaude must be packaged as a Claude Code plugin first.

### 7. `--fork-session` -- conversation branching (Low-Medium)

**What**: Expose `--fork-session` as `v c --fork` to branch a conversation while preserving history.

**Use case**: "Try a different approach" workflows. Fork the current session, get a new session ID, but keep the full conversation history up to the fork point. The original session stays intact for comparison or rollback.

**Note**: Session-scoped permissions reset on fork (user must re-approve tools).

**Implementation**: New flag on `v c`:

```python
parser.add_argument("--fork", dest="fork_session", metavar="SESSION",
                    help="Fork from an existing session")
```

When used, pass `--fork-session <old-uuid>` to Claude. The new super session would record the fork origin in its JSON:

```json
{
  "id": "new-uuid",
  "forked_from": "old-uuid",
  ...
}
```

**Dependency**: Requires #1 (`--session-id`) to be implemented first so the fork source is a shared ID.

**Files**: `src/supervisor/commands/c.py` (new flag + fork logic), `src/supervisor/session.py` (fork metadata)

### 8. `--debug-file` -- session troubleshooting (Low-Medium)

**What**: Capture Claude's debug logs to a predictable, branch-scoped location.

**Implementation**: When a debug flag is set (e.g., `v c --debug`), add:

```python
debug_dir = branch_dir(repo, branch) / "debug"
debug_dir.mkdir(exist_ok=True)
cmd += ["--debug-file", str(debug_dir / f"{session_id}.log")]
```

**Path convention**: `repos/<repo>/branches/<branch>/debug/<session-id>.log`

The debug directory would be gitignored in the context repo. Logs are inspectable after the session ends.

**Files**: `src/supervisor/commands/c.py` (new flag + path construction)

### 9. `--tools` -- restricted sessions (Low)

**What**: Restrict available tools for special session types.

**Use case**: Read-only audit sessions where Claude should analyze but not modify code:

```python
cmd += ["--tools", "Read,Grep,Glob,Bash"]
```

**Niche**: Only relevant for branches where you want Claude to investigate without making changes. Most sessions need full tool access. Could be triggered by a `--readonly` flag on `v c`.

**Files**: `src/supervisor/commands/c.py` (conditional flag)

## Reference: Claude Code Built-in Tools

All 26 built-in tools available to Claude Code sessions. Relevant for `--tools` restrictions (#9) and `--agent` tool configuration (#4).

| Category | Tools |
|----------|-------|
| File operations | Read, Edit, Write, MultiEdit |
| Search | Grep, Glob |
| Execution | Bash |
| Web | WebFetch, WebSearch |
| Git | EnterWorktree, ExitWorktree |
| MCP | (dynamically loaded per config) |
| Agents/Skills | Agent (subagents), Skill (custom commands) |
| Scheduling | CronCreate, CronDelete, CronList |
| Tasks | TaskCreate, TaskGet, TaskList, TaskUpdate |
| Notebooks | NotebookEdit |
| LSP | LSP |
| Deferred | ToolSearch |

**Notable for super integration**:
- **CronCreate**: Could poll staging deploy status during long sessions
- **Skill**: Custom skills loaded per-repo via `--plugin-dir`
- **Agent**: Subagent configuration (tools, model, effort, isolation) is relevant for `--agent` design
- **EnterWorktree/ExitWorktree**: Claude's built-in worktree navigation -- may overlap with `v switch`

## Reference: Plugin System

Plugins bundle skills, agents, hooks, MCP servers, LSP servers, and output styles. Key details:

| Aspect | Detail |
|--------|--------|
| Loading | `--plugin-dir <path>` at launch |
| Namespacing | Commands appear as `/plugin-name:skill-name` |
| Config | User prompted at install; secrets stored in keychain |
| Data | Persistent directory at `${CLAUDE_PLUGIN_DATA}` |
| Paths | `${CLAUDE_PLUGIN_ROOT}` available in templates |
| Channels | Can inject messages from external sources |
| Restrictions | Plugin agents CANNOT set `permissionMode`, `hooks`, or `mcpServers` |

## Implementation Plan

Recommended implementation order based on priority, effort, and dependencies:

| Phase | Items | What changes | Effort |
|-------|-------|-------------|--------|
| Phase 1 | #1 `--session-id`, #2 `--name` | Two lines in `cmd_c()` | 15 min |
| Phase 2 | #3 `--settings` (basic) | New settings builder, start with env vars and effort | 1-2 hours |
| Phase 3 | #4 `--agent` | Agent definition file + flag | 30 min |
| Phase 4 | #5 `--effort`, #8 `--debug-file` | Conditional flags in `cmd_c()` | 30 min |
| Phase 5 | #6 `--plugin-dir` | Conditional plugin loading | 15 min (after BetterClaude plugin exists) |
| Phase 6 | #7 `--fork-session`, #9 `--tools` | New CLI flags + session metadata | 1 hour |

Phase 1 is a trivial win with immediate value. Phase 2 is the architectural investment that enables everything else. Phases 3-6 can be done incrementally.

## Files That Change

| File | Changes | Phases |
|------|---------|--------|
| `src/supervisor/commands/c.py` | Add flags to `cmd` list, new `build_session_settings()`, new CLI args | All |
| `src/supervisor/session.py` | Fork metadata field | 6 |
| `.claude/agents/super-worker.md` | New agent definition | 3 |
| `src/supervisor/cli.py` | New `--fork`, `--debug`, `--readonly` args on `c` subparser | 4, 6 |
| `docs/cli.md` | Regenerate via `v gendocs` | After any CLI arg changes |

## Relationship to Other TODOs

| TODO | Relationship |
|------|-------------|
| `context-injection-consolidation.md` | `--settings` (#3) can carry the `systemPromptFile` path, complementing the consolidated context rendering. Phase 2 of this TODO and that TODO work together. |
| `claude-code-hooks.md` | `--settings` (#3) could inject branch-specific hooks. The hooks TODO's `pre-edit-guard` and `post-edit-handler` could be configured dynamically per branch instead of statically. |
| `context-injection-audit.md` | Shared UUID (#1) simplifies the hook chain by giving all layers the same session identity. |
| `supervisor-mcp-server.md` | `--settings` (#3) could dynamically add the supervisor MCP server to sessions that need it. |

## Related: BetterClaude Session State

A separate TODO exists at `~/Projects/BetterClaude/todo/unified-session-state.md` describing a unified session state system. The super-side integration points are:

1. Use `--session-id` (#1) to share UUID with Claude
2. BetterClaude writes to `~/.betterclaude/sessions/<uuid>.json` with branch/repo/Linear metadata
3. Hooks read/write that state file using the session ID from stdin JSON
4. `--plugin-dir` (#6) loads BetterClaude skills into the session
