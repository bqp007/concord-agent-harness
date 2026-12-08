# repo-notes

Files here are keyed by the main checkout's folder name (`repo_name()` in concord.py), so a
worktree reads its main checkout's notes.

- `<repo-dir-name>.md`: binding facts for executors — test runner, entry points, conventions.
  concord.py prepends it to every executor task and adds it to every review prompt (flash, packet, pull
  request) for that repository, truncated at 4000 characters.
- A `Risk floor <tier>: <globs>` line in that file (tier low, medium or high) raises the review tier of any
  phase that changes a matching non-test file, and the tier each such file needs at the pull-request gate: a
  phase review names the reviewer the raised tier needs, and `--pr-status` counts the file covered only by a
  review at the raised tier or above.
- A ``Suite: `<command>` (tests: <globs>)`` line names the repository's whole test suite for the old-test check
  (`concord.py --suite`): a command that runs every test file and writes JUnit XML into `$CONCORD_SUITE_RESULTS`, and
  the globs of the files whose base versions run on the candidate: the tests and the files that change how they run.
  A glob matches the whole path or the file name. Globs that match no file of the base, and a base run in which no
  test passes, stop the check (exit 2); a file the globs leave out, such as test settings in `pyproject.toml`, comes
  from the candidate. With this line, `--pr-status` prints REVIEWED only after the check passed on the pull request's
  head. For pytest, on one line:

  ```text
  Suite: `pytest -q --continue-on-collection-errors --junitxml="$CONCORD_SUITE_RESULTS/junit.xml"` (tests: tests/**, conftest.py)
  ```

This README is the only file shipped in `~/.claude/concord/repo-notes/`.
