# Interfaces

For the calls of a library or a service, or the boundary between two teams. Where the project already has a convention, the convention wins.

## What it promises

- Write only what a caller can observe. For each line, ask whether the caller's code depends on it. "After `close` returns, the file can be deleted" is a promise.
- Scheduling, caching, loading and memory use are internal. Leave them out, and do not ask the owner to decide them.

## How to present it

In this order: the calls, with one line for each parameter; the input check, as a table; one example of the output for each call; the output fields; the errors.

```text
Notes.summarize(text, maxWords)
Notes.summarizeBatch(texts, maxWords)

text      string    One note.
texts     [string]  The notes to summarize, at most 20.
maxWords  int       The longest summary, in words.
```

| Input | `result` | `reason` |
| --- | --- | --- |
| More than 10,000 characters | `null` | `too_long` |
| No letters | `null` | `no_letters` |
| Valid | an object with the summary | `null` |

```json
Notes.summarizeBatch(["Buy milk and eggs before Friday.", "42"], 12)

{
  "modelVersion": "7",
  "items": [
    { "reason": null,         "result": { "text": "Shopping before Friday." } },
    { "reason": "no_letters", "result": null }
  ]
}
```

## Calls and output

- A call returns its result, directly or as a promise. It takes no callbacks.
- A batch call takes a list and returns a list in the same order: `items[i]` answers `texts[i]`, so items need no ids.
- A field that cannot differ between the items of one call appears once, beside the list. Test each field of an item: could two items of one call differ in it?
- The input check runs before the work, in the order of its table, and the first match wins. Input that does not pass is a normal answer with a `reason`. An error means that the whole call failed.
- The output is flat: no wrapper object that adds no information.
- Logs carry codes, numbers and versions, never the caller's content.

Before you carry a shape over, compare it with public interfaces of the same kind. A reviewer's finding that makes the output harder to read is not an improvement.

## Comparing the three designs

- **Depth.** How much behaviour is behind how little the caller must learn: calls, parameters, rules, errors?
- **Locality.** When the behaviour changes, how many places change, and how many of them are in the caller's code?
- **Seams.** Where can an implementation be exchanged? A seam pays only where two implementations exist.
