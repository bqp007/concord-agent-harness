---
name: plan
description: Divide a ticket into parts that separate agents build and prove, after the owner has settled the open decisions and approved the outcomes. Use it when a ticket has two or more parts that do not need each other's code. For a ticket with one part, work directly - ask only what changes the outcome, and report the outcomes you checked.
---

A part is work one agent can finish and prove without another part's code. A plan says what each part achieves, never how.

Open decisions are the owner's: missing requirements, design choices, boundaries, constraints. Find facts yourself. Ask all ready questions in one round, each with a recommendation, until none remain; write answers into the plan. In run-to-the-end mode, use and report your recommendations.

`.concord/<ticket>.md` gives each part its goal, boundary (paths, interfaces), one to five outcomes, model and evidence. An outcome is one sentence of behaviour plus a check that can fail: a command, test or manual step.

For three or more parallel parts, or high risk, a fresh agent looks once for how it fails. Then the owner approves, except in run-to-the-end mode.

A part starts on the cheapest model when every outcome has a running check, else on yours. A failure moves it one model up; after two, do it yourself.

An executor gets only its part; parallel parts get a worktree each. It returns each outcome's check and result, what it needs outside its boundary, or why it cannot finish. Ask the owner before an outcome changes.

Before joining, an out-of-boundary change fails its part; join and recheck every outcome. Read the diff once against lean-change and repo rules; correct it. A fresh agent reviews a diff touching authentication, money, data loss, a public interface, or over 400 lines.

Report each outcome's evidence; each part's model, tokens and time; what is open or unchecked. Never commit.
