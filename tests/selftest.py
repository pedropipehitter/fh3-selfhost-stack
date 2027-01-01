#!/usr/bin/env python3
"""Run the version watch for real on versions with a known answer.

    python3 tests/selftest.py passes|breaks|inconclusive

Both sides are fixed here, so a new upstream release cannot change the result.
A failed download proves nothing either way: it is a warning, not a failure.
Nothing is reported anywhere.
"""
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import stackcheck
from stackcheck import DEPS, ROOT, UNKNOWN, WORKS

CASES = {  # dependency, version to try, versions to start from
    "passes": ("dozzle", "v11.6.7", {"dozzle": "v11.6.6"}),
    # Paperless-ngx 3.6.3 cannot import Office files with Tika 4.
    "breaks": ("tika", "4.3.0", {"tika": "3.4.0.0", "paperless-ngx": "3.6.3", "gotenberg": "8.40.0"}),
    "inconclusive": ("dozzle", "v11.6.999", {"dozzle": "v11.6.7"}),
}


def judge(case, result):
    """proved, failed, or unproven because something could not be downloaded."""
    pinned, tries = result["pinned"], result["tries"]
    if pinned == UNKNOWN or (case != "inconclusive" and UNKNOWN in tries):
        return "unproven"
    if case == "inconclusive":
        good = result["outcome"] == "inconclusive" and pinned == WORKS and tries == [UNKNOWN]
    else:
        good = result["outcome"] == {"passes": "update", "breaks": "break"}[case]
    return "proved" if good else "failed"


def main(argv):
    if len(argv) != 1 or argv[0] not in CASES:
        raise SystemExit(__doc__)
    name, version, start = CASES[argv[0]]
    with tempfile.TemporaryDirectory(prefix="selftest-") as tmp:
        root = Path(tmp) / "repo"
        shutil.copytree(ROOT, root, symlinks=True, ignore=shutil.ignore_patterns(".git", ".env", "backups", "workspace", "lpm"))
        for dep in DEPS:
            if dep["name"] in start:
                stackcheck.set_version(dep, start[dep["name"]], root)
        subprocess.run([sys.executable, str(root / "tests" / "watch.py"), "try", name, version], cwd=root, check=True)
        result = json.loads((root / "report.json").read_text())
    verdict = judge(argv[0], result)
    line = (f"self-test {argv[0]}: {name} {result['current']} to {version}: {result['outcome']} "
            f"(pinned={result['pinned']}, tries={result['tries']})")
    print(result["reason"])
    if verdict == "unproven":
        print(f"::warning::{line}. A download failed, so this proved nothing.")
    print(f"{line}: {verdict.upper()}")
    return 1 if verdict == "failed" else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
