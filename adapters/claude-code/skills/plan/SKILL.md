---
name: concord:plan
description: Draft an editable PLAN_<ticket>.md for a code change - scope, the parts with their boundaries and order, a tester phase, file scope, and acceptance checks that tell the intended change from broken code - and return the draft. Use it when someone asks for a plan or wants a task scoped before code is written, and as the planning step of /concord:run; the draft can be edited, verified with /concord:verify-plan, or passed to /concord:run execute or /concord:run delegate.
argument-hint: <task> [execute|delegate]
---

# Plan

A plan is ready when an implementer who never saw this conversation can deliver each phase, and when each phase's acceptance tells the intended change from plausible wrong work. It is written to be edited: the owner reads it, changes it and passes it on.

Read only until you can name the files, the callers and the acceptance commands: the repository notes (`~/.claude/concord/repo-notes/<repo>.md`), the code, the spec or design the task names, the `Cases:` file the notes name, and the skills that fit; no edits. Where a language server is set up for the repository, ask it for a symbol's definition, its callers and the tests that use it instead of searching the text, and read the spans it points to; read a whole file when its structure is what you decide about. Paste the ticket verbatim into `## Ticket`. Load `concord:design-review`: each consequential choice it finds goes under `## Defaults taken`. Cut every item the goal does not need. A small task with a clear outcome (one part, a few files) needs no plan, and so does one that fits in one session, unless it runs in delegate mode with executors cheaper than this session's model: say so, and `/concord:run` takes the direct route.

Write `PLAN_<ticket>.md` early, on one page, at the repository root in the format of `~/.claude/concord/PLAN_TEMPLATE.md`, whose notes give the rules for each field (never `PLAN.md`; ask before overwriting). Keep it out of git: if `git check-ignore -q PLAN_<ticket>.md` fails, add `/PLAN_*.md` to `$(git rev-parse --git-common-dir)/info/exclude`.

- Phases: an Expect phase first (`Executor: tester`), one phase per part, and a Join phase last, as the template shows. A part is one coherent change with its `Files:`, `Purpose:`, `Risk:`, its boundary (`Interfaces:`) and acceptance; state nothing inside a part: its internals, unit tests and method are the executor's. `After: <phase> (<reason>)` only for a real wait: a phase waits for the tests it runs, and phases that share a file wait or take forks.
- Split: when a ticket has parts that can land and be reviewed apart, because they share no files and meet at an interface you can state exactly, and the whole is more than one review can judge well, write a split plan instead of phases (the template's `## Split` table). You decide it from the plan, not from how long the session may run.
- Implementer: the mode decides `Executor:` before the plan is verified, so the approved plan names who writes each phase. Execute: `planner` on every phase but the Expect phase (`tester`). Delegate: `planner` for what costs less to write than to specify, code it already wrote while testing, and docs; `opus` for a part with `Risk: high`; the cheapest capable executor in models.conf for other bulky, well-specified work, cheapest tier first (an executor order in `~/.claude/concord/OWNER.md` wins over these tiers); all out → the fallback `implementer-opus55`, said in one line; paid executors only after asking. No mode given: ask.

## Result

The draft's path, or that the task needs no plan; the choices for the owner, each with its default (`## Defaults taken`); one line per phase (executor, risk, waits); what you cut. Return the draft to the caller: verification, approval and implementation belong to `/concord:verify-plan` and `/concord:run`.
