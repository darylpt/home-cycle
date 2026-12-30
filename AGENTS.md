## Agent skills

### Issue tracker

Issues and specs live in this repo's GitHub Issues; use the `gh` CLI. See `docs/agents/issue-tracker.md`.

### Triage labels

Use `needs-triage`, `needs-info`, `ready-for-agent`, `ready-for-human`, and `wontfix`. See `docs/agents/triage-labels.md`.

### Domain docs

Use the single-context domain-doc layout. See `docs/agents/domain.md`.

### Household Assistant integration

For bot integration routes or receipt behavior, use `.agents/skills/homecycle-integration/SKILL.md` before changing app code. Its release and current-contract gates are mandatory.

## Development completion gates

For all scoped changes, including direct repository sessions and tasks outside `/poteto-mode`, follow [the local development workflow](docs/agents/workflow.md). Non-trivial application work requires independent review; browser-visible changes require targeted Playwright verification after implementation/review fixes and before the checkpoint commit. Broaden checks before release, use isolated data and honor fast commit hooks when they are actually installed.


## Local feature commits

For future scoped feature and bug-fix tasks, commit locally after the required review, public-workflow verification and documentation pass, before starting another independent behavior. Plan large work as working, independently verified checkpoints, not arbitrary line-count batches. The lead stages only task-owned paths or hunks; preserve unrelated staged/unstaged work and report ambiguous ownership instead of sweeping it into a commit. Honor hooks; pushing, merging and history rewriting need separate authorization. Report commit SHAs and subjects. Shared cross-repository details are in the [Household Assistant commit policy](../household-assistant/docs/agent-workflow-decision.md#local-commits-and-checkpoints).


## UI / Frontend Task Execution Pipeline

When executing `/poteto-mode` for UI tasks:

1. **Pass 1 (UX Architecture):** 
   - Skill: `ui-ux-pro-max-skill`
   - Focus: Component layout, state handling, copywriting, WCAG compliance.

2. **Pass 2 (Aesthetic & Visual Identity):** 
   - Skill: `frontend-design`
   - Focus: Color palette, typography scale, visual hierarchy. 
   - Guardrails: No generic purple gradients, no tracked-out ALL-CAPS headers, no generic card overload.

3. **Pass 3 (Senior Engineering & Verification):** 
   - Skill: `senior-frontend`
   - Focus: Production-grade React, TypeScript, Tailwind CSS, clean modular structure, zero console logs.
   - Verification: Run the repository-appropriate domain and Playwright gates from `docs/agents/workflow.md` before the affected commit; do not invent lint/type-check commands for tools absent from this stack.
