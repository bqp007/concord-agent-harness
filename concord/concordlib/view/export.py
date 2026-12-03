"""The export folder: each file written whole, what an earlier export left removed, and the guard that keeps it out of
the records."""
import os
import re
import stat
import tempfile
from typing import Dict, List, Optional

from .load import _read_text


MANIFEST = ".govern-view"


def write_export(out: str, files: Dict[str, str]) -> None:
    """Write `files` ({relative path: text}) into `out` as UTF-8, then the manifest MANIFEST: a first line
    "# govern.py view: the files this export holds", then each written path, sorted, one per line. Before writing,
    read the manifest an earlier export left (if any): every path it lists that `files` does not hold is removed
    (only paths inside `out`), then each folder that became empty, deepest first, but never `out` itself. A file
    the manifest does not list is never touched. Each page, and the manifest last, is written whole through a new
    file in its own folder, so a symlink planted at a page or the manifest is replaced, never followed."""
    real_out = os.path.realpath(out)
    prefix = real_out.rstrip(os.sep) + os.sep

    def inside(rel: str) -> Optional[str]:
        """The path of `rel` under `out` when it is a relative path with no ".." part that stays inside `out`."""
        if not rel or os.path.isabs(rel) or ".." in re.split(r"[\\/]", rel):
            return None
        full = os.path.join(out, rel)
        real = os.path.join(os.path.realpath(os.path.dirname(full)), os.path.basename(full))
        return full if real.startswith(prefix) else None

    mask = os.umask(0)          # read the umask once (view is single-threaded): pages keep the mode open() gave them
    os.umask(mask)

    def write_whole(full: str, text: str) -> None:
        """Write `text` to `full` as UTF-8 with "\n" line ends through a temporary file in its own folder, then
        replace `full` with it. The file keeps the mode a plain open() left it: an existing regular file's own mode,
        else 0666 less the umask (not mkstemp's 0600). Remove the temporary file on any error and re-raise."""
        try:
            st = os.lstat(full)
            mode = stat.S_IMODE(st.st_mode) if stat.S_ISREG(st.st_mode) else 0o666 & ~mask
        except FileNotFoundError:
            mode = 0o666 & ~mask
        fd, tmp = tempfile.mkstemp(dir=os.path.dirname(full), prefix="." + os.path.basename(full) + "-",
                                   suffix=".tmp")
        try:
            os.fchmod(fd, mode)
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(text)
            os.replace(tmp, full)
        except BaseException:
            try:
                os.remove(tmp)
            except OSError:
                pass
            raise

    manifest = os.path.join(out, MANIFEST)
    old = _read_text(manifest) if os.path.isfile(manifest) else None
    emptied = set()
    for line in (old or "").splitlines()[1:]:
        rel = line.strip()
        full = inside(rel) if rel and rel != MANIFEST and not rel.startswith("#") else None
        if full is None or rel in files:
            continue
        if os.path.isfile(full) or os.path.islink(full):
            try:
                os.remove(full)
            except OSError:
                continue
            parent = os.path.dirname(rel)
            while parent:
                emptied.add(parent)
                parent = os.path.dirname(parent)
    for rel in sorted(emptied, key=lambda p: (-p.count("/") - p.count(os.sep), p)):
        full = inside(rel)
        if full is not None and os.path.isdir(full) and not os.path.islink(full):
            try:
                os.rmdir(full)                 # only an empty folder goes
            except OSError:
                pass
    os.makedirs(out, exist_ok=True)
    written = []
    for rel in sorted(files):
        full = inside(rel)
        if full is None:
            raise ValueError("refusing to write outside --out: %s" % rel)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        write_whole(full, files[rel])
        written.append(rel)
    write_whole(manifest, "# govern.py view: the files this export holds\n"
                + "".join(rel + "\n" for rel in written))


def _guarded_by(path: str, folders: List[str]) -> Optional[str]:
    """The first of `folders` that `path` is or lies inside, else None: by realpath prefix, and by file identity
    (st_dev, st_ino) for every existing ancestor of `path`, since a case-insensitive file system (the macOS default)
    spells one folder in several ways."""
    real = os.path.realpath(path)
    for folder in folders:
        if (real + os.sep).startswith(os.path.realpath(folder).rstrip(os.sep) + os.sep):
            return folder
    ids = {}
    for folder in folders:
        try:
            st = os.stat(folder)
        except OSError:
            continue
        ids.setdefault((st.st_dev, st.st_ino), folder)
    cur = real
    while True:
        try:
            st = os.stat(cur)
        except OSError:
            st = None
        if st is not None and (st.st_dev, st.st_ino) in ids:
            return ids[(st.st_dev, st.st_ino)]
        parent = os.path.dirname(cur)
        if parent == cur:
            return None
        cur = parent
