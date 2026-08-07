# The 10-Minute AI Agent Handoff Checklist

## Stop re-explaining your work every time you change AI tools

Use this checklist whenever you move a task between Claude Code, Codex, Hermes, or another AI coding client.

**Outcome:** the next agent gets the decision context it needs — without receiving hidden prompts, internal reasoning, secrets, or an unbounded transcript.

---

## 1. Name the handoff in one line

Write one sentence before sharing any context:

> “Continue the checkout refactor: the schema migration is done, tests fail in the webhook retry path, and the next decision is whether retries belong in the queue or service layer.”

If you cannot write this sentence, do not dump the entire conversation yet. Find the decision first.

---

## 2. Share decisions, not every message

The receiving agent needs these five facts:

- **Goal:** what outcome are we trying to reach?
- **Current state:** what changed or was already attempted?
- **Constraints:** what must not change?
- **Evidence:** which test, error, file, or result matters?
- **Next decision:** what should the agent decide or do next?

Avoid: “Here is my whole chat history.”

---

## 3. Remove what should never cross the handoff

Before you share context, verify that it excludes:

- system and developer prompts;
- bootstrap instructions and environment dumps;
- chain-of-thought or encrypted reasoning;
- API keys, tokens, cookies, passwords, and authorization headers;
- large terminal logs and raw tool output;
- unrelated personal or customer data.

A good context handoff is smaller than the source conversation.

---

## 4. Link to evidence instead of pasting it

Prefer references the next agent can inspect:

```text
Failing test: tests/test_webhooks.py::test_retry
Changed files: app/webhooks/retry.py, app/queue.py
Decision record: docs/decisions/004-retry-boundary.md
```

This keeps the handoff auditable and prevents stale copied output.

---

## 5. State the next action as a testable question

Bad:

> “Can you continue?”

Better:

> “Run the failing retry test, identify why the retry counter is not persisted, then propose the smallest fix. Do not change the public API.”

The receiving agent should know what success looks like.

---

## 6. Keep source access read-only by default

A context bridge should read session stores, not modify them.

Ask before enabling anything that can:

- write to another agent’s session store;
- copy configuration between clients;
- install skills or MCP servers;
- expose local context over the public internet.

---

## 7. Treat cloud and local clients differently

Local MCP clients can often run a local `stdio` command. Cloud clients cannot access your computer directly.

If you need a browser-based or cloud client to access local context, you need:

- an authenticated HTTPS gateway;
- explicit access control;
- rate limits;
- a decision about what leaves the machine.

Never solve this with an unauthenticated public tunnel.

---

## 8. Use this handoff template

```md
## Task
[The outcome we need]

## Current state
[What changed, what was tried, what is true now]

## Constraints
[What must not change / privacy / scope limits]

## Evidence
[Files, tests, errors, links]

## Next action
[One concrete, testable next step]
```

---

## 9. Validate the receiving agent’s understanding

Before it edits anything, ask it to return:

1. its one-sentence understanding of the task;
2. the files or evidence it will inspect;
3. the next action it proposes.

This catches wrong assumptions before they become code changes.

---

## 10. Automate only after the safety contract is clear

Automation should make the safe workflow easier — not quietly broaden access.

Use a context bridge when you want a local, read-only, sanitized view of work across AI coding agents.

**agent-context-mcp** provides one MCP interface for Claude Code, Codex, and Hermes — local-first, read-only, and sanitized before output.

Repository: https://github.com/mosafly/agent-context-mcp
