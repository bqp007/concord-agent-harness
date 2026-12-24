# Concord

A workflow for coding agents that agrees a design with the owner before any code, divides a ticket into decoupled parts only when that pays, and proves each part against outcomes the owner approved.

## Language

### Work

**Ticket**:
One request for a change, as the owner states it.
_Avoid_: Task, issue, story

**Part**:
Work that one executor can finish and prove without the code of another part.
_Avoid_: Phase, stage, step, work package

**Mechanical part**:
A part whose change is the same edit repeated, with no decision to make, such as a rename.

**Model ladder**:
The order of models from cheapest to the coordinator's own. A part whose outcomes all have checks that run starts at the bottom and moves up one step on each failure.
_Avoid_: Tiering, routing, escalation

**Interface**:
The agreed shape where two parts meet, or where a caller meets the code it calls. It is a boundary, not a solution.
_Avoid_: Contract, API (when the meaning is this boundary)

**Outcome**:
One sentence of behaviour plus the method to see it: a command, a test name or a manual step. It can fail, and it names no file or function.
_Avoid_: Acceptance criterion, requirement, expectation

**Plan**:
The parts of one ticket, each with its goal, its boundary and its outcomes, plus the interfaces between them. It contains no solution.
_Avoid_: Spec, design, breakdown

**Design**:
The agreed shape of what will be built: its principles, its mechanism and the decisions that are hard to reverse. A plan divides it into parts.
_Avoid_: Spec, architecture

**Open decision**:
A choice that belongs to the owner and that the ticket does not settle. A fact the coordinator can look up is not one.
_Avoid_: Question, ambiguity, gap

**Grilling**:
The exchange in which the coordinator puts every open decision to the owner, each with a recommendation, until none is left. A design or a plan is its result.
_Avoid_: Interview, clarification, Q&A

**Direct path**:
Work on a ticket with no plan and no executor: the coordinator does it alone.
_Avoid_: Fast path, simple mode

### Roles

**Owner**:
The person who states the ticket, approves the plan and accepts the result.
_Avoid_: User, developer, reviewer

**Coordinator**:
The session the owner talks to. It writes the plan, starts the executors and checks the join.
_Avoid_: Planner, orchestrator, dispatcher

**Executor**:
An agent that receives one part and returns the change with its evidence.
_Avoid_: Implementer, worker, sub-agent

**Brief**:
What an executor receives: the goal, the boundary and the outcomes of one part, with nothing on method.
_Avoid_: Prompt, instructions, task description

### Checks

**Evidence**:
For each outcome, the check that was run and its result.
_Avoid_: Report, proof, summary

**Join**:
The point where finished parts are put together and their outcomes are checked as one change.
_Avoid_: Merge, integration

**Lean change**:
A change in which each changed line traces to the ticket or to an approved outcome, and each behaviour has one place.
_Avoid_: Clean code, minimal diff

**Lean Test**:
The smallest set of checks that shows the outcomes hold and nothing that worked before is broken.
_Avoid_: Test phase, QA, coverage

**Plan check**:
One independent challenge of a plan before the owner sees it, done once and never repeated for the same plan.
_Avoid_: Verification, verdict

**Review**:
One independent read of the finished change, started by facts in the diff and not by a label.
_Avoid_: Audit, phase review

**Run to the end**:
A mode in which the owner's approval of the plan is skipped and each open decision is recorded with the default that was used.
