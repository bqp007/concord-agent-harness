---
name: design-review
description: Agree a design with the owner before any code - an interface, a data pipeline, the folders and files of a repository, or a list of tasks to challenge. Use it when the owner asks to grill, design, review or restructure one of these, or finds a repository scattered or too large. To divide a ticket whose design is settled among agents, use plan.
---

A design is agreed before anything is built. The owner decides; you reason, find facts, ask and recommend.

- **The owner's list comes first.** Each item is kept, cut or open. Imagine it removed: if its complexity reappears elsewhere, it stays; if the complexity goes too, propose the cut. Nothing leaves the scope without the owner's word.
- **Questions come in rounds.** Open decisions form a tree. A round holds every question whose prerequisites are settled, and no other. Each stands alone: full sentences, its cases, one example, your recommendation and its reason. Look facts up yourself.
- **A choice has alternatives.** Three agents design an interface separately, each under one constraint: fewest entry points, simplest common call, most room to grow. Recommend one, or a mix.
- **The mechanism is visible.** A diagram shows how each list and number is produced. Each number names its source: data, a document, or your own choice.
- **Additions are marked.** A rule, defence or limit the owner did not raise is a proposal, and you say it is yours.

The written design is short: principles, one overview diagram, one table of steps, and the decisions that are hard to reverse, each with its default. Settle smaller choices in the conversation.

It is done when no decision is open and the owner confirms it. Until then, write no code. In run-to-the-end mode, use and report your recommendations.

For an interface, read [interfaces.md](interfaces.md). For an existing repository or module, read [structure.md](structure.md).
