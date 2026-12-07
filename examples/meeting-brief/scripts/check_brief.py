#!/usr/bin/env python3
"""Check that a meeting brief retains its three required headings."""

import argparse
import re
from pathlib import Path


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("brief", type=Path)
    args = parser.parse_args()
    try:
        text = args.brief.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        parser.error(str(exc))
    headings = re.findall(r"^##\s+([^\n]+)", text, flags=re.MULTILINE)
    missing = [
        title for title in ("Decisions", "Actions", "Open questions") if title not in headings
    ]
    if missing:
        print("Missing sections: " + ", ".join(missing))
        return 1
    print("Meeting brief has all three sections.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
