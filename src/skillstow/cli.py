"""Command-line interface and reports for SkillStow."""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

from . import __version__
from .artifact import Bundle, BundleError, read_tree, read_zip, write_zip
from .validate import validate


def sha256_arg(value: str) -> str:
    if not re.fullmatch(r"[a-fA-F0-9]{64}", value):
        raise argparse.ArgumentTypeError("expected a 64-character hexadecimal SHA-256 digest")
    return value.lower()


def parser() -> argparse.ArgumentParser:
    cli = argparse.ArgumentParser(
        prog="skillstow", description="Check and build reproducible Agent Skills ZIPs."
    )
    cli.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    commands = cli.add_subparsers(dest="command", required=True)
    check = commands.add_parser("check", help="check a skill directory before packaging")
    check.add_argument("directory", type=Path)
    pack = commands.add_parser("pack", help="validate a directory and build a ZIP")
    pack.add_argument("directory", type=Path)
    pack.add_argument("--output", "-o", type=Path, help="ZIP path (default: ./<skill-name>.zip)")
    verify = commands.add_parser("verify", help="check a ZIP without extracting it")
    verify.add_argument("archive", type=Path)
    verify.add_argument(
        "--against", type=Path, metavar="DIR", help="compare with a skill directory"
    )
    verify.add_argument(
        "--sha256", type=sha256_arg, metavar="HEX", help="require this archive digest"
    )
    for command in (check, pack, verify):
        command.add_argument("--json", action="store_true", help="return a versioned JSON report")
    return cli


def compare(expected: Bundle, actual: Bundle) -> list[BundleError]:
    errors = []
    if expected.name != actual.name:
        errors.append(
            BundleError("STOW_NAME", f"Expected skill {expected.name!r}, found {actual.name!r}.")
        )
    before, after = expected.files, actual.files
    differences = [
        *(
            BundleError("MISSING_MEMBER", "Expected file is missing from ZIP.", p)
            for p in sorted(before.keys() - after.keys())
        ),
        *(
            BundleError("EXTRA_MEMBER", "Unexpected file is present in ZIP.", p)
            for p in sorted(after.keys() - before.keys())
        ),
    ]
    errors.extend(differences)
    for path in sorted(before.keys() & after.keys()):
        if before[path].data != after[path].data:
            errors.append(BundleError("CONTENT_CHANGED", "File bytes differ from source.", path))
        if expected.compare_modes and before[path].executable != after[path].executable:
            errors.append(BundleError("MODE_CHANGED", "Executable bit differs from source.", path))
    return errors


def summarize(report: dict, bundle: Bundle) -> None:
    report["skill"] = bundle.name
    report["files"] = len(bundle.files)
    report["bytes"] = sum(len(file.data) for file in bundle.files.values())
    report["members"] = [
        {
            "path": path,
            "bytes": len(asset.data),
            "sha256": asset.sha256,
            "executable": asset.executable,
        }
        for path, asset in sorted(bundle.files.items())
    ]


def run(args: argparse.Namespace, report: dict) -> list[BundleError]:
    if args.command == "verify":
        bundle, digest = read_zip(args.archive, args.sha256)
        summarize(report, bundle)
        report["sha256"] = digest
        errors = validate(bundle)
        if args.against is not None:
            source = read_tree(args.against)
            errors.extend(compare(source, bundle))
        return errors
    bundle = read_tree(args.directory)
    summarize(report, bundle)
    errors = validate(bundle)
    if args.command == "pack" and not errors:
        target = args.output or Path(f"{bundle.name}.zip")
        if target.suffix.lower() != ".zip":
            raise BundleError("OUTPUT_SUFFIX", "Output path must end in .zip.")
        if target.resolve().is_relative_to(args.directory.resolve()):
            raise BundleError("OUTPUT_INSIDE_SKILL", "Write the ZIP outside the skill directory.")
        report["sha256"] = write_zip(bundle, target)
        report["archive"] = str(target)
    return errors


def printable(value: str) -> str:
    return "".join(c if c.isprintable() else ascii(c)[1:-1] for c in value)


def emit(report: dict, as_json: bool) -> None:
    if as_json:
        print(json.dumps(report, ensure_ascii=True))
        return
    if not report["ok"]:
        diagnostics = report["diagnostics"]
        for problem in diagnostics[:100]:
            where = problem.get("path", "")
            if where and "line" in problem:
                where = f"{where}:{problem['line']}"
            location = f" {printable(where)}:" if where else ""
            print(f"{problem['code']}{location} {printable(problem['message'])}", file=sys.stderr)
        if len(diagnostics) > 100:
            print(
                f"… {len(diagnostics) - 100} more diagnostics; use --json for all.", file=sys.stderr
            )
        return
    label = {"check": "Checked", "pack": "Packed", "verify": "Verified"}[report["command"]]
    print(f"{label} {report['skill']}: {report['files']} files, {report['bytes']} bytes")
    if "archive" in report:
        print(f"ZIP: {printable(report['archive'])}")
    if "sha256" in report:
        print(f"SHA-256: {report['sha256']}")


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    report: dict = {"schema_version": 1, "command": args.command}
    code = 0
    try:
        errors = run(args, report)
    except BundleError as exc:
        errors = [exc]
    except (OSError, ValueError) as exc:
        errors = [BundleError("IO_ERROR", str(exc))]
        code = 2
    report["ok"] = not errors
    report["diagnostics"] = [
        {"code": error.code, "message": str(error)}
        | ({"path": error.path} if error.path else {})
        | ({"line": error.line} if error.line is not None else {})
        for error in errors
    ]
    emit(report, args.json)
    return code or int(bool(errors))
