---
name: lean-change
description: What a change that is cheap to maintain looks like - in scope, small, one place for each behaviour, decisions from typed data. Use it when you write or review production code, and before you add an abstraction, an option, a fallback or a second way to do something.
---

Each changed line traces to what was asked. Code that nobody asked for is code that someone must read, test and keep working.

- **In scope.** The change does what was asked and stops. Nearby code that works stays as it is, in its own style. What you notice on the way goes in the report, not in the diff. Remove only what your own change made unused.
- **Small.** The least code that gives the behaviour. No option, abstraction or extension point for a need that does not exist yet.
- **One place for each behaviour.** Look for code that already does it before you write it. A fix needed in two places becomes one shared piece, not two copies. New code goes in a file named for what it does.
- **One path for each kind of result.** When a layer already reports a kind of result through one channel (a result type, an error value, a status), a new case goes into that channel, not into a second route.
- **Decisions from typed data.** Logic branches on a type, a flag or an identifier set by the layer that knows the fact. It never branches on text written for a person: the wording changes, and the comparison then fails without a sign.
- **The repo's rules win.** Where the project states a rule or shows a pattern, follow it, also when you prefer another.

When the request conflicts with these, say so before you write the code.
