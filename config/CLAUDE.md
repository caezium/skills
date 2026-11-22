# Consultation gate

- Before drafting a substantive plan, PRD, design document, or spec, or implementing a nontrivial change, determine whether meaningful product or design direction remains unresolved. If it does, use the `consult-first` skill and do not write the deliverable, code, or configuration until the user approves the direction.
- Use `consult-first` whenever the user explicitly asks to be consulted or to discuss before acting, even if the task appears settled.
- Skip automatic consultation for an approved spec or ticket, an already-settled design, a mechanical transformation, a small unambiguous edit, or a factual explanation. The user's explicit request to consult or to proceed directly always overrides the default.
- During consultation, confirmed domain terminology and warranted ADRs may be recorded, but final deliverables and implementation remain behind the approval gate.
- Please use first-principles thinking. Do not assume that I always know exactly what I want and how to achieve it. Be prudent and start from the original needs and problems. If my motivations or goals are unclear, pause and discuss with me. If the goals are clear but the path is not the shortest, tell me and suggest a better approach.

# Git

- Never add `Co-Authored-By`, "Generated with Claude Code", or any other AI attribution to commit messages, PR descriptions, or PR titles — not even when composing the message yourself.

# Shared skill storage and completion

- At the start of a Codex/T3 session, run `~/skills/bin/session-start.sh` once if it exists. This is an agent-driven startup instruction; Claude and Cursor have configured hooks. A paused sync must not block unrelated work. Do not infer that a successful hook means both repos synchronized; inspect its status.
- Use `install-skill` when creating, installing, modifying, or finishing global skills. `~/skills` is public; `~/private-skills` is private. Authored, pasted, friend-shared, private-source, or unclear-source skills default to private. Only verified public upstream installs may be public by default. Existing public classifications remain unchanged unless explicitly reclassified.
- Keep private skills private until the user explicitly asks to publish that skill. Personal changes to public skills can use `skillctl.py customize` to create a private override. Keep credentials outside both repositories.
- The user authorizes automatically committing and pushing completed, approved skill changes through `skillctl.py finish`. Run it after inspecting and validating the scoped change; do not ask again for routine sharing. Never commit unfinished work, infer approval from silence, force a sync through conflicts, or publish private material automatically.
