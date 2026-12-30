#!/usr/bin/env python3
"""Read the local SSH login only when OpenSSH prompts for this account."""

import os
import re
import sys
from pathlib import Path


def main():
    if len(sys.argv) != 2 or sys.stdout.isatty():
        return 1
    path = Path(os.environ["WORKBENCH_SSH_LOGIN"])
    fields = {}
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        if line.strip():
            key, value = re.split("[:：=]", line, maxsplit=1)
            fields[key.strip().lower()] = value.strip()
    target = fields["user"] + "@" + fields["ip"]
    if not sys.argv[1].startswith(target + "'s password:") or not fields["password"]:
        return 1
    sys.stdout.write(fields["password"] + "\n")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        sys.exit(1)
