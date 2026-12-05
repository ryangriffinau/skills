---
name: planning-workflow-with-handoff
description: Draft a comprehensive plan and a context-complete prompt for an independent model
status: refining
version: 0.10.0
tags: [planning, prompts]
updated: 2026-11-25
---

# planning-workflow-with-handoff

> Retired on 2026-12-06. Do not install. It is kept for history. The original prompt follows below the line.

## Why it was retired

The owner retired it as redundant. Jeffrey's jsm `planning-workflow` skill covers the same process: draft a plan, get competing plans from other frontier models, then merge them with GPT Pro as the final arbiter.

## Use instead

- Use `planning-workflow` from the jsm skills.
- `planning-workflow` names the other models but gives no prompt to send them. When another model needs a brief, ask the agent for a self-contained prompt. Tell it to include the project context, ideas, decisions, constraints and file excerpts, because the other model has no file access.

To remove an installed copy, run `npx skills remove planning-workflow-with-handoff -g`.

---

Please use /planning-workflow to draft your own comprehensive plan. Please provide a prompt for another frontier model that has no context to draft its own plan. Ensure that no ideas or decisions have been lost. I'll return this for you to compare and synthesise with your own plan and complete the remaining planning process.

Assume the other frontier model has no file access, but it will have access to the planning-workflow skill either directly or through context documents. Make the handoff prompt self-contained by including all relevant project context, ideas, decisions, constraints, and file excerpts needed to draft its plan; do not rely on it opening files or following local file paths.
