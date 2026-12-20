"""Separate robustness experiment: restart detection at 80, not a subset of 60 firsts."""

import sys
from pathlib import Path

import cohort
import labels


def run(fold):
    dest = cohort.HOME / "strong"
    dest.mkdir(exist_ok=True)
    if fold == "select":
        base = cohort.sql

        def at80(q):
            return base(q.replace("score>=60", "score>=80"))

        cohort.sql = at80
        cohort.build()
        (dest / "audit.json").write_bytes(Path("audit.json").read_bytes())
    else:
        if not (cohort.HOME / "locked.json").exists():
            raise ValueError("missing original lock")
        labels.HOME = dest
        (dest / "locked.json").write_bytes((cohort.HOME / "locked.json").read_bytes())
        labels.materialize(fold)


if __name__ == "__main__":
    run(sys.argv[1])
