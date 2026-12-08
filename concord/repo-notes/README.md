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
  A glob matches the whole path or the file name. The command runs every test even after a failure (no `-x`,
  `--maxfail` or `&&` between test commands; one runner rather than several steps), exits 0 when every test passed
  and 1 when a test failed, as pytest does (wrap a runner whose statuses differ; no `|| true`), keeps the PYTHONPATH
  it is given (`PYTHONPATH=src:$PYTHONPATH`, not `PYTHONPATH=src`) in every Python process, also a worker that writes
  results, imports the code under test from its working folder, not from an installed copy or an editable install,
  and gives its result files the same names in every run. Globs that match no file of the base, a base run in which
  no test passes, a base run whose exit status does not match its results, a test the candidate fails that the base
  did not report, a run that imports the tree's code from elsewhere or hides its imports from the check (`python
  -I`, tox), and a result file that is no JUnit XML report stop the check (exit 2); a file the globs leave out,
  such as test settings in `pyproject.toml`, comes from the candidate. With this line, `--pr-status` prints REVIEWED only
  after the check passed on the pull request's head under the line as it stands. For pytest, on one line:

  ```text
  Suite: `pytest -q --continue-on-collection-errors --junitxml="$CONCORD_SUITE_RESULTS/junit.xml"` (tests: tests/**, conftest.py)
  ```

This README is the only file shipped in `~/.claude/concord/repo-notes/`.
