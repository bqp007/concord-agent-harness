---
name: lean-test
description: Find the smallest set of checks that proves a change - the existing test to keep or extend, the test that is missing, or that existing coverage is enough. Use it when you write, select, review or remove a test, when a change turns a test red, and before you add a guard or a validation.
---

A test earns its place when it catches a failure that the other tests miss, and passes on every change the spec allows. A test that breaks on an allowed change slows all later work and protects nothing.

Enough is:

- **Complete.** Each behaviour the change must have, with how it fails on input a caller can send, has one assertion that fails when the behaviour breaks. Behaviours come from the outcomes or the requirement, not from the lines changed.
- **Minimal.** You can name the failure each case catches that no other case catches. Keep, extend or correct an existing test before you add one. "Existing coverage is enough" is a valid answer.
- **Consistent with the suite.** A test that turns red is evidence: the source of its expectation decides whether the code or the test changes. No expectation stays for behaviour that the change removed.

The expected value comes from a source that outranks the code: the spec, a contract that others consume, a law such as a round trip. It does not come from the code's own output, a copied constant or a tuned config value.

Test through an interface that real callers use. Validate input once, where it enters the system. Add no guard for a state that cannot occur.

After a part is done, run the check of each outcome, then the existing tests of the changed area. Stop when the three properties hold.

For an unclear case, read [principles.md](principles.md).
