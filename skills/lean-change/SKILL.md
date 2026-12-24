---
name: lean-change
description: What a change that is cheap to maintain looks like - in scope, small, one place for each behaviour, decisions from typed data. Use it when you write or review production code, and before you add an abstraction, an option, a fallback or a second way to do something.
---

Each changed line traces to what was asked. Code that nobody asked for must still be read, tested and kept working.

- **In scope.** Nearby code that works stays as it is, in its own style. What you notice on the way goes in the report, not in the diff. Remove only what your own change made unused.
- **Every reader follows.** A changed name, path, type or behaviour reaches everything that uses it, also where no compiler looks: samples, scripts, path strings, documents. Build or run each, or report it unchecked.
- **Small.** The least code that gives the behaviour. No option, abstraction or extension point without a present need.
- **One place for each behaviour.** Look for code that already does it before you write it. A fix needed in two places becomes one shared piece. New code goes in a file named for what it does.
- **One path for each kind of result.** A new case goes into the channel that already reports its kind of result (a result type, an error value, a status), not into a second route.
- **Decisions from typed data.** Logic branches on a type, a flag or an identifier set by the layer that knows the fact, never on text written for a person: the wording changes, and the comparison fails silently.
- **The repo's rules win.** Follow the project's rules and patterns, also when you prefer others.

When the request conflicts with these, say so before you write code.
