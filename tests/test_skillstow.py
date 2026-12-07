"""Exercise the CLI against real trees, ZIPs, and an extracted sample."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
import warnings
import zipfile
from pathlib import Path
from unittest.mock import patch

from skillstow.artifact import BundleError, read_tree, read_zip

REPO = Path(__file__).resolve().parents[1]
DEMO = REPO / "examples" / "meeting-brief"
ROOT = "review-notes"
HEADER = f"---\nname: {ROOT}\ndescription: Review a short brief.\n---\n"


class SkillStowTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.workspace = Path(temporary.name)
        self.skill = self.workspace / ROOT
        self.skill.mkdir()
        self.zip = self.workspace / "bundle.zip"
        self.write("SKILL.md", HEADER + "# Review notes\n")

    def write(self, name: str, data: str | bytes, *, executable=False) -> Path:
        path = self.skill / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data.encode() if isinstance(data, str) else data)
        if executable:
            path.chmod(0o755)
        return path

    def command(self, *args: Path | str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, "-m", "skillstow", *map(str, args)],
            cwd=self.workspace,
            capture_output=True,
            text=True,
            timeout=15,
            encoding="utf-8",
            env={**os.environ, "PYTHONUTF8": "1"},
            check=False,
        )

    def report(self, *args: Path | str, code=0) -> dict:
        result = self.command(*args, "--json")
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        self.assertEqual(result.stderr, "")
        report = json.loads(result.stdout)
        self.assertEqual(report["schema_version"], 1)
        self.assertEqual(report["ok"], code == 0)
        return report

    def issues(self, *args: Path | str, code=1) -> list[str]:
        return [r["code"] for r in self.report(*args, code=code)["diagnostics"]]

    def make_zip(self, entries, compression=zipfile.ZIP_STORED):
        with zipfile.ZipFile(self.zip, "w", compression=compression) as archive:
            for path, data in entries:
                archive.writestr(path, data)

    def test_check_json_includes_manifest_and_hash(self):
        self.write("assets/example.txt", b"hello")
        info = self.report("check", self.skill)
        self.assertEqual(info["skill"], ROOT)
        self.assertEqual(info["files"], 2)
        row = info["members"][1]
        self.assertEqual(row["path"], "assets/example.txt")
        self.assertEqual(row["sha256"], hashlib.sha256(b"hello").hexdigest())

    def test_reproducibility_and_round_trip(self):
        self.write("references/guidé.md", "A guide.\n")
        script = self.write("scripts/run.py", "print('ok')\n", executable=True)
        first = self.report("pack", self.skill, "-o", self.zip)
        os.utime(script, (1_000_000_000, 1_000_000_000))
        other = self.workspace / "elsewhere" / ROOT
        shutil.copytree(self.skill, other)
        another_zip = self.workspace / "another.zip"
        second = self.report("pack", other, "-o", another_zip)
        self.assertEqual(first["sha256"], second["sha256"])
        self.assertEqual(self.zip.read_bytes(), another_zip.read_bytes())
        self.assertEqual(first["sha256"], hashlib.sha256(self.zip.read_bytes()).hexdigest())
        checked = self.report(
            "verify", self.zip, "--against", self.skill, "--sha256", first["sha256"].upper()
        )
        self.assertEqual(checked["members"], first["members"])
        with zipfile.ZipFile(self.zip) as archive:
            self.assertEqual(archive.namelist(), sorted(archive.namelist()))
            self.assertTrue(
                all(info.date_time == (1980, 1, 1, 0, 0, 0) for info in archive.infolist())
            )
            mode = (archive.getinfo(f"{ROOT}/scripts/run.py").external_attr >> 16) & 0o777
            self.assertEqual(mode, 0o644 if os.name == "nt" else 0o755)

    def test_demo_can_be_packed_verified_and_used(self):
        self.report("pack", DEMO, "-o", self.zip)
        checked = self.report("verify", self.zip, "--against", DEMO)
        self.assertEqual(checked["files"], 4)
        target = self.workspace / "sample"
        with zipfile.ZipFile(self.zip) as archive:
            archive.extractall(target)  # Only extract the trusted archive built by this test.
        sample = target / "meeting-brief"
        result = subprocess.run(
            [
                sys.executable,
                str(sample / "scripts/check_brief.py"),
                str(sample / "assets/brief.md"),
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
            timeout=10,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("has all three sections", result.stdout)
        broken = sample / "assets/brief.md"
        broken.write_text("# Incomplete\n", encoding="utf-8")
        result = subprocess.run(
            [sys.executable, str(sample / "scripts/check_brief.py"), str(broken)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
            timeout=10,
        )
        self.assertEqual(result.returncode, 1)
        self.assertIn("Missing sections: Decisions, Actions, Open questions", result.stdout)

    def test_detects_missing_changed_extra_and_mode_changes(self):
        self.write("references/missing.txt", "not linked")
        self.write("assets/new.txt", "new source bytes")
        self.write("scripts/run.py", "pass\n", executable=True)
        self.make_zip(
            [
                (f"{ROOT}/SKILL.md", (self.skill / "SKILL.md").read_bytes()),
                (f"{ROOT}/assets/new.txt", "old source bytes"),
                (f"{ROOT}/assets/extra.txt", "only in archive"),
                (f"{ROOT}/scripts/run.py", "pass\n"),
            ]
        )
        self.report("verify", self.zip)
        expected = ["MISSING_MEMBER", "EXTRA_MEMBER", "CONTENT_CHANGED"]
        if os.name != "nt":
            expected.append("MODE_CHANGED")
        self.assertEqual(self.issues("verify", self.zip, "--against", self.skill), expected)

    def test_archive_sha256_mismatch(self):
        self.report("pack", self.skill, "-o", self.zip)
        self.assertEqual(self.issues("verify", self.zip, "--sha256", "0" * 64), ["DIGEST_MISMATCH"])

    def test_pack_refuses_an_existing_output_and_keeps_bytes(self):
        self.zip.write_bytes(b"keep")
        self.assertEqual(self.issues("pack", self.skill, "-o", self.zip), ["OUTPUT_EXISTS"])
        self.assertEqual(self.zip.read_bytes(), b"keep")
        self.assertEqual(list(self.workspace.glob(".skillstow-*")), [])

    def test_output_format_and_destination(self):
        self.assertEqual(self.issues("pack", self.skill, "-o", "file.tar"), ["OUTPUT_SUFFIX"])
        self.assertEqual(
            self.issues("pack", self.skill, "-o", self.skill / "file.zip"), ["OUTPUT_INSIDE_SKILL"]
        )
        self.report("pack", self.skill)
        self.assertTrue((self.workspace / f"{ROOT}.zip").is_file())

    def test_hidden_parents_allowed_but_hidden_children_excluded(self):
        self.write(".env", "do not package")
        self.write(".git/config", "do not package")
        self.write("scripts/__pycache__/run.pyc", "do not package")
        self.write("scripts/run.pyo", "do not package")
        self.write(".DS_Store", "do not package")
        self.write("assets/subdir/test.txt", "include")
        other = self.workspace / ".agents" / "skills" / ROOT
        shutil.copytree(self.skill, other)
        packed = self.report("pack", other, "-o", self.zip)
        self.assertEqual(
            [x["path"] for x in packed["members"]], ["SKILL.md", "assets/subdir/test.txt"]
        )

    def test_relative_paths_reference_definitions_images_and_unicode(self):
        self.write("assets/size (big).svg", "<svg/>")
        self.write("assets/café.txt", "élan")
        self.write("references/guide.md", "Read [asset](../assets/caf%C3%A9.txt).\n")
        self.write("scripts/a.py", "pass\n")
        self.write(
            "SKILL.md",
            HEADER
            + """
[Use this guide][guide]
![Image](<assets/size (big).svg>)
Read `scripts/a.py` from the directory.
[Jump](#section) and [docs](https://example.test/guide).

[guide]: references/guide.md "a title"

```md
[Ignore an example](references/missing.md)
```
""",
        )
        self.report("check", self.skill)

    def test_missing_case_external_and_nested_diagnostics(self):
        self.write("References/guide.md", "[missing](other.md)\n")
        self.write(
            "SKILL.md",
            HEADER
            + """
[Wrong case](references/guide.md)

[Outside](../guide.md)

[Absolute](file:///notes.txt)

[External](https://example.invalid/ignore)

`scripts/missing.py`
""",
        )
        info = self.report("check", self.skill, code=1)
        self.assertEqual(
            [(x["path"], x["line"], x["code"]) for x in info["diagnostics"]],
            [
                ("SKILL.md", 6, "REFERENCE_CASE"),
                ("SKILL.md", 8, "OUTSIDE_BUNDLE"),
                ("SKILL.md", 10, "OUTSIDE_BUNDLE"),
                ("SKILL.md", 14, "MISSING_REFERENCE"),
                ("References/guide.md", 1, "MISSING_REFERENCE"),
            ],
        )

    def test_reference_requires_real_intermediate_directories(self):
        self.write("book.txt", "note")
        self.write("SKILL.md", HEADER + "[Guide](missing/../book.txt)\n\n[Book](book.txt/)\n")
        self.assertEqual(
            self.issues("check", self.skill), ["MISSING_DIRECTORY", "MISSING_DIRECTORY"]
        )
        self.write("assets/example.txt", "note")
        self.write("SKILL.md", HEADER + "[Guide](assets/../book.txt)\n")
        self.report("check", self.skill)

    def test_dotfile_reference_does_not_pass(self):
        self.write(".hidden.md", "hidden")
        self.write("SKILL.md", HEADER + "[Hidden](.hidden.md).\n")
        self.assertEqual(self.issues("pack", self.skill, "-o", self.zip), ["MISSING_REFERENCE"])
        self.assertFalse(self.zip.exists())

    def test_bundled_license_must_ship(self):
        self.write(
            "SKILL.md",
            HEADER.replace("brief.\n", "brief.\nlicense: LICENSE.md\n") + "Instructions\n",
        )
        report = self.report("check", self.skill, code=1)
        self.assertEqual(report["diagnostics"][0]["code"], "MISSING_REFERENCE")
        self.assertEqual(report["diagnostics"][0]["line"], 4)
        self.write("LICENSE.md", "Sample license.\n")
        self.report("check", self.skill)

    def test_frontmatter_is_strict_but_supports_crlf_bom_and_block_scalars(self):
        text = f"\ufeff---\r\nname: {ROOT}\r\ndescription: >\r\n  This is a multiline\r\n  description.\r\n---\r\n# Review\r\n"
        self.write("SKILL.md", text)
        self.report("check", self.skill)
        for document, code in [
            ("# Skill\n", "FRONTMATTER"),
            ("---\nname: incomplete\n", "FRONTMATTER"),
            ("---\n[one, two]\n---\ntext\n", "FRONTMATTER"),
            (HEADER.replace("a short brief.", "a \x00 brief.") + "text\n", "FRONTMATTER"),
            (HEADER.replace(ROOT, "another-skill") + "text\n", "SKILL_NAME"),
            (
                HEADER.replace("Review a short brief.", '""') + "text\n",
                "DESCRIPTION",
            ),
            (HEADER.replace("Review a short brief.", "true") + "text\n", "DESCRIPTION"),
            (HEADER.replace("Review a short brief.", "x" * 1025) + "text\n", "DESCRIPTION"),
            (
                HEADER.replace(f"name: {ROOT}", f"name: {ROOT}\nname: {ROOT}") + "text\n",
                "FRONTMATTER",
            ),
            (HEADER.replace("Review a short brief.", "*alias") + "text\n", "FRONTMATTER"),
            (
                HEADER.replace("Review a short brief.", "!!not-a-safe-tag value") + "text\n",
                "FRONTMATTER",
            ),
            (HEADER + "\n", "EMPTY_SKILL"),
        ]:
            with self.subTest(code=code, start=document[:32]):
                self.write("SKILL.md", document)
                self.assertEqual(self.issues("check", self.skill), [code])

    def test_non_utf8_and_large_markdown(self):
        self.write("assets/bad.md", b"\x80")
        self.write("assets/large.md", b"x" * (512 * 1024 + 1))
        self.assertEqual(self.issues("check", self.skill), ["TEXT_ENCODING", "DOC_LIMIT"])

    def test_missing_or_misnamed_skill(self):
        (self.skill / "SKILL.md").unlink()
        self.write("skill.md", HEADER + "# Review\n")
        issue = self.report("check", self.skill, code=1)["diagnostics"][0]
        self.assertEqual(issue["code"], "MISSING_SKILL")
        self.assertIn("Rename 'skill.md'", issue["message"])

    @unittest.skipIf(os.name == "nt", "symlinks may require extra privileges on Windows")
    def test_symlink_rejected_without_opening_target(self):
        (self.skill / "script.py").symlink_to(self.workspace / "private.py")
        self.assertEqual(self.issues("check", self.skill), ["SYMLINK"])
        alias = self.workspace / "alias"
        alias.symlink_to(self.skill, target_is_directory=True)
        self.assertEqual(self.issues("check", alias), ["NOT_DIRECTORY"])

    @unittest.skipIf(os.name == "nt", "POSIX FIFO test")
    def test_special_files_do_not_block(self):
        os.mkfifo(self.skill / "pipe")
        self.assertEqual(self.issues("check", self.skill), ["SPECIAL_FILE"])
        os.mkfifo(self.zip)
        self.assertEqual(self.issues("verify", self.zip), ["BAD_ZIP"])

    def test_verify_zip_rejects_case_aliases_and_file_directory_collisions(self):
        main = (f"{ROOT}/SKILL.md", HEADER + "# Review\n")
        for a, b in [
            ("Assets/first.txt", "assets/second.txt"),
            ("A.txt", "A.txt/file.md"),
            ("café.txt", "cafe\u0301.txt"),
        ]:
            with self.subTest(a=a, b=b):
                self.make_zip([main, (f"{ROOT}/{a}", "a"), (f"{ROOT}/{b}", "b")])
                self.assertEqual(self.issues("verify", self.zip), ["PATH_COLLISION"])

    def test_verify_rejects_duplicate_zip_members(self):
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", UserWarning)
            self.make_zip([(f"{ROOT}/SKILL.md", HEADER + "# Review\n")] * 2)
        self.assertEqual(self.issues("verify", self.zip), ["DUPLICATE_MEMBER"])

    def test_verify_rejects_nonportable_paths(self):
        for bad in ("../etc", "aux.txt", "docs/guide.", "docs//file.md", "docs///file.md"):
            with self.subTest(bad=bad):
                self.make_zip([(f"{ROOT}/{bad}", "data")])
                self.assertEqual(self.issues("verify", self.zip), ["BAD_PATH"])

    def test_zip_backslash_rejection_is_portable(self):
        # ZipInfo normalizes Windows separators when writing. Change the raw
        # name in both headers so this fixture is the same on every platform.
        path = f"{ROOT}/docs~file.txt"
        self.make_zip([(path, b"data")])
        raw = self.zip.read_bytes()
        self.assertEqual(raw.count(path.encode()), 2)
        self.zip.write_bytes(raw.replace(path.encode(), path.replace("~", "\\").encode()))
        self.assertEqual(self.issues("verify", self.zip), ["BAD_PATH"])

    def test_zip_layout_and_dotfile_rejection(self):
        main = (f"{ROOT}/SKILL.md", HEADER + "# Review\n")
        for entries, error in [
            ([], "EMPTY_ZIP"),
            ([("SKILL.md", "data")], "BAD_LAYOUT"),
            ([main, ("another-skill/example.md", "extra")], "BAD_LAYOUT"),
            ([main, (f"{ROOT}/.env", "excluded")], "EXCLUDED_MEMBER"),
        ]:
            with self.subTest(error=error):
                self.make_zip(entries)
                self.assertEqual(self.issues("verify", self.zip), [error])

    def test_zip_symlink_does_not_get_extracted(self):
        info = zipfile.ZipInfo(f"{ROOT}/scripts/linked.py")
        info.create_system = 3
        info.external_attr = (stat.S_IFLNK | 0o777) << 16
        self.make_zip([(info, "../elsewhere.py")])
        self.assertEqual(self.issues("verify", self.zip), ["SPECIAL_FILE"])
        self.assertFalse((self.workspace / ROOT / "scripts").exists())

    def test_accepts_deflated_zip_and_explicit_directory_entries(self):
        self.make_zip(
            [
                (f"{ROOT}/", b""),
                (f"{ROOT}/references/", b""),
                (f"{ROOT}/SKILL.md", HEADER + "[Guide](references/guide.md)\n"),
                (f"{ROOT}/references/guide.md", "A guide\n"),
            ],
            compression=zipfile.ZIP_DEFLATED,
        )
        self.report("verify", self.zip, "--against", self.skill, code=1)
        self.report("verify", self.zip)

    def test_rejects_non_zip_and_a_member_with_bad_crc(self):
        self.zip.write_bytes(b"this is not a ZIP")
        self.assertEqual(self.issues("verify", self.zip), ["BAD_ZIP"])
        self.make_zip([(f"{ROOT}/SKILL.md", HEADER + "# Review\n")])
        self.zip.write_bytes(self.zip.read_bytes().replace(b"# Review", b"# Broken"))
        self.assertEqual(self.issues("verify", self.zip), ["BAD_ZIP"])

    def test_checked_in_demo_matches_source_and_documented_fingerprint(self):
        sample = REPO / "docs" / "meeting-brief.zip"
        report = self.report("verify", sample, "--against", DEMO)
        self.assertIn(report["sha256"], (REPO / "README.md").read_text(encoding="utf-8"))
        self.assertIn(report["sha256"], (REPO / "docs" / "index.html").read_text(encoding="utf-8"))

    def test_size_limits_applied_before_accepting_data(self):
        self.write("assets/large.txt", "x" * 2048)
        self.make_zip([(f"{ROOT}/assets/large.txt", "x" * 2048)], zipfile.ZIP_DEFLATED)
        with patch("skillstow.artifact.MAX_BYTES", 1024):
            for reader, path in [(read_tree, self.skill), (read_zip, self.zip)]:
                with self.subTest(reader=reader), self.assertRaises(BundleError) as error:
                    reader(path)
                self.assertEqual(error.exception.code, "SIZE_LIMIT")
        with patch("skillstow.artifact.MAX_ZIP_BYTES", 10):
            with self.assertRaises(BundleError) as error:
                read_zip(self.zip)
            self.assertEqual(error.exception.code, "SIZE_LIMIT")

    def test_path_entry_limits(self):
        self.write("a.txt", "a")
        self.write("b.txt", "b")
        with patch("skillstow.artifact.MAX_ENTRIES", 2):
            with self.assertRaises(BundleError) as error:
                read_tree(self.skill)
            self.assertEqual(error.exception.code, "ENTRY_LIMIT")

    def test_plain_text_errors_and_cli_status_codes(self):
        command = self.command("check", "missing")
        self.assertEqual(command.returncode, 2)
        self.assertIn("IO_ERROR", command.stderr)
        self.assertEqual(self.issues("check", "missing", code=2), ["IO_ERROR"])
        command = self.command("verify", self.zip, "--sha256", "invalid")
        self.assertEqual(command.returncode, 2)
        self.assertIn("64-character", command.stderr)
        self.write("SKILL.md", HEADER + "[missing](a.md)\n")
        command = self.command("check", self.skill)
        self.assertEqual(command.returncode, 1)
        self.assertIn("MISSING_REFERENCE SKILL.md:5:", command.stderr)
        self.assertEqual(command.stdout, "")
        command = self.command("--version")
        self.assertEqual(command.returncode, 0)
        self.assertEqual(command.stdout.strip(), "skillstow 0.1.0")
