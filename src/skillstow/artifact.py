"""Read skill trees and ZIPs into a bounded, platform-neutral file inventory."""

from __future__ import annotations

import hashlib
import os
import re
import stat
import tempfile
import unicodedata
import zipfile
import zlib
from dataclasses import dataclass, field
from io import BytesIO
from pathlib import Path

MAX_BYTES = 32 * 1024 * 1024
MAX_ENTRIES = 4096
# Leave room for central-directory metadata in an otherwise full source tree.
MAX_ZIP_BYTES = 40 * 1024 * 1024
SAFE_ROOT = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*\Z")
WINDOWS_DEVICE = re.compile(r"(?:con|prn|aux|nul|com[1-9¹²³]|lpt[1-9¹²³])\Z", re.I)


class BundleError(Exception):
    """The input cannot be represented as a portable skill bundle."""

    def __init__(self, code: str, message: str, path: str = "", line: int | None = None):
        super().__init__(message)
        self.code = code
        self.path = path
        self.line = line


@dataclass(frozen=True)
class Asset:
    data: bytes = field(repr=False)
    executable: bool = False

    @property
    def sha256(self) -> str:
        return hashlib.sha256(self.data).hexdigest()


@dataclass
class Bundle:
    name: str
    files: dict[str, Asset]
    # Windows cannot reliably infer POSIX executable bits from a local folder.
    compare_modes: bool = True


def check_root(name: str) -> None:
    if len(name) > 64 or not SAFE_ROOT.fullmatch(name):
        raise BundleError("BAD_ROOT", "Use a lowercase, hyphenated skill name (1–64 characters).")
    check_segment(name)


def check_segment(segment: str) -> None:
    forbidden = '<>:"/\\|?*'
    if (
        not segment
        or segment in (".", "..")
        or any(c in forbidden or unicodedata.category(c) in {"Cc", "Cs", "Cf"} for c in segment)
        or segment.endswith((".", " "))
        or len(segment.encode("utf-8")) > 255
        or WINDOWS_DEVICE.fullmatch(segment.split(".", 1)[0].rstrip(" "))
    ):
        raise BundleError("BAD_PATH", f"Non-portable path segment: {segment!r}.")


def folded(path: str) -> str:
    return unicodedata.normalize("NFC", unicodedata.normalize("NFC", path).casefold())


class PathIndex:
    """Reject case/Unicode aliases and file-versus-directory collisions."""

    def __init__(self) -> None:
        self.entries: dict[str, tuple[str, bool]] = {}

    def add(self, path: str, directory: bool) -> None:
        parts = path.split("/")
        if len(parts) > 24 or len(path) > 512:
            raise BundleError("BAD_PATH", "Path exceeds the archive depth or length limit.", path)
        prefix = ""
        for i, part in enumerate(parts):
            check_segment(part)
            prefix = f"{prefix}/{part}" if prefix else part
            key = folded(prefix)
            value = (prefix, directory or i < len(parts) - 1)
            old = self.entries.setdefault(key, value)
            if old != value:
                raise BundleError("PATH_COLLISION", f"Conflicts with {old[0]!r}.", path)
            if len(self.entries) > MAX_ENTRIES:
                raise BundleError("ENTRY_LIMIT", f"Bundle has more than {MAX_ENTRIES} entries.")


def ignored(name: str) -> bool:
    return name.startswith(".") or name == "__pycache__" or name.endswith((".pyc", ".pyo"))


def is_link(info: os.stat_result) -> bool:
    # Windows directory junctions are reparse points, not necessarily symlinks.
    attrs = getattr(info, "st_file_attributes", 0)
    return stat.S_ISLNK(info.st_mode) or bool(attrs & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def read_tree(root: Path) -> Bundle:
    root_info = root.lstat()
    if is_link(root_info) or not stat.S_ISDIR(root_info.st_mode):
        raise BundleError("NOT_DIRECTORY", "Expected a real skill directory, not a link.")
    # Preserve the final component of normal relative paths, including `.`.
    name = Path(os.path.abspath(root)).name
    check_root(name)
    files: dict[str, Asset] = {}
    index = PathIndex()
    remaining = MAX_BYTES

    def walk(directory: Path, prefix: str = "") -> None:
        nonlocal remaining
        with os.scandir(directory) as entries:
            # Count before sorting so malformed trees do not allocate unbounded lists.
            children = []
            for entry in entries:
                if len(children) >= MAX_ENTRIES:
                    raise BundleError(
                        "ENTRY_LIMIT", f"Directory has more than {MAX_ENTRIES} entries."
                    )
                children.append(entry)
        for entry in sorted(children, key=lambda child: child.name):
            if ignored(entry.name):
                continue
            path = prefix + entry.name
            file_path = Path(entry.path)
            info = entry.stat(follow_symlinks=False)
            if is_link(info):
                raise BundleError("SYMLINK", "Links are not included in portable bundles.", path)
            if stat.S_ISDIR(info.st_mode):
                index.add(path, True)
                walk(file_path, path + "/")
            elif stat.S_ISREG(info.st_mode):
                index.add(path, False)
                if info.st_size > remaining:
                    raise BundleError("SIZE_LIMIT", "Bundle exceeds 32 MiB of file data.", path)
                flags = os.O_RDONLY | getattr(os, "O_BINARY", 0)
                flags |= getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
                with os.fdopen(os.open(file_path, flags), "rb") as stream:
                    info = os.fstat(stream.fileno())
                    if not stat.S_ISREG(info.st_mode):
                        raise BundleError("SPECIAL_FILE", "Expected a regular file.", path)
                    data = stream.read(remaining + 1)
                remaining -= len(data)
                if remaining < 0:
                    raise BundleError("SIZE_LIMIT", "Bundle exceeds 32 MiB of file data.", path)
                files[path] = Asset(data, os.name != "nt" and bool(info.st_mode & 0o111))
            else:
                raise BundleError("SPECIAL_FILE", "Expected a regular file or directory.", path)

    walk(root)
    return Bundle(name, files, compare_modes=os.name != "nt")


def read_zip(path: Path, expected_digest: str | None = None) -> tuple[Bundle, str]:
    """Read a ZIP without extracting or installing its contents."""
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NONBLOCK", 0)
    with os.fdopen(os.open(path, flags), "rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise BundleError("BAD_ZIP", "Expected a regular ZIP file.")
        data = stream.read(MAX_ZIP_BYTES + 1)
    if len(data) > MAX_ZIP_BYTES:
        raise BundleError("SIZE_LIMIT", "ZIP exceeds the 40 MiB input limit.")
    sha256 = hashlib.sha256(data).hexdigest()
    if expected_digest is not None and sha256 != expected_digest:
        raise BundleError("DIGEST_MISMATCH", f"Expected {expected_digest}; found {sha256}.")
    # Hash and inspect the same bytes rather than re-reading a mutable input file.
    try:
        with zipfile.ZipFile(BytesIO(data)) as archive:
            return read_members(archive), sha256
    except (zipfile.BadZipFile, NotImplementedError, RuntimeError, EOFError, zlib.error) as exc:
        raise BundleError("BAD_ZIP", f"Cannot read ZIP: {exc}.") from exc


def read_members(archive: zipfile.ZipFile) -> Bundle:
    entries = archive.infolist()
    if len(entries) > MAX_ENTRIES + 1:
        raise BundleError("ENTRY_LIMIT", f"ZIP has more than {MAX_ENTRIES + 1} entries.")
    if not entries:
        raise BundleError("EMPTY_ZIP", "ZIP contains no files.")
    root: str | None = None
    files: dict[str, Asset] = {}
    index = PathIndex()
    seen: set[str] = set()
    total = 0
    for info in entries:
        directory = info.is_dir()
        member = info.orig_filename
        if member != info.filename or "\\" in member:
            raise BundleError("BAD_PATH", "ZIP member has an invalid or ambiguous name.", member)
        member = member[:-1] if directory else member
        parts = member.split("/")
        if member in seen:
            raise BundleError("DUPLICATE_MEMBER", "ZIP member is present more than once.", member)
        seen.add(member)
        name = parts[0]
        if len(parts) == 1 and not directory:
            raise BundleError("BAD_LAYOUT", "ZIP must contain exactly one skill folder.", member)
        if root is None:
            check_root(name)
            root = name
        if name != root:
            raise BundleError("BAD_LAYOUT", "ZIP must contain exactly one skill folder.", member)
        mode = info.external_attr >> 16 if info.create_system == 3 else 0
        if stat.S_IFMT(mode) not in (0, stat.S_IFDIR if directory else stat.S_IFREG):
            raise BundleError("SPECIAL_FILE", "ZIP contains a link or a special file.", member)
        if info.flag_bits & 1:
            raise BundleError("BAD_ZIP", "Encrypted members are not supported.", member)
        if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
            raise BundleError("BAD_ZIP", "Only stored and deflated members are supported.", member)
        if directory and info.file_size:
            raise BundleError("BAD_ZIP", "Directory member contains data.", member)
        relative = "/".join(parts[1:])
        if relative:
            index.add(relative, directory)
        elif len(parts) > 1:
            raise BundleError("BAD_PATH", "ZIP member has an empty name.", member)
        if any(ignored(part) for part in parts[1:]):
            raise BundleError(
                "EXCLUDED_MEMBER", "Hidden files and Python caches are not bundled.", member
            )
        if directory:
            with archive.open(info) as stream:
                stream.read(1)  # Also check the local header and CRC of directory records.
            continue
        total += info.file_size
        if total > MAX_BYTES:
            raise BundleError("SIZE_LIMIT", "ZIP exceeds 32 MiB of expanded file data.", member)
        with archive.open(info) as stream:
            data = stream.read(info.file_size + 1)
        if len(data) != info.file_size:
            raise BundleError("BAD_ZIP", "ZIP member size does not match the header.", member)
        files[relative] = Asset(data, bool(mode & 0o111))
    assert root is not None
    return Bundle(root, files)


def write_zip(bundle: Bundle, target: Path) -> str:
    """Write a stored ZIP, atomically installing it without replacing an existing path."""
    fd, name = tempfile.mkstemp(prefix=".skillstow-", suffix=".zip", dir=target.parent)
    temporary = Path(name)
    try:
        with os.fdopen(fd, "w+b") as stream:
            with zipfile.ZipFile(stream, "w", allowZip64=False) as archive:
                for path, asset in sorted(bundle.files.items()):
                    info = zipfile.ZipInfo(f"{bundle.name}/{path}", date_time=(1980, 1, 1, 0, 0, 0))
                    info.create_system = 3  # Store POSIX mode regardless of the build host.
                    info.external_attr = (
                        stat.S_IFREG | (0o755 if asset.executable else 0o644)
                    ) << 16
                    archive.writestr(info, asset.data)
            stream.seek(0)
            digest = hashlib.sha256()
            for chunk in iter(lambda: stream.read(64 * 1024), b""):
                digest.update(chunk)
        try:
            os.link(temporary, target)
        except FileExistsError as exc:
            raise BundleError(
                "OUTPUT_EXISTS", "Output already exists; choose a different ZIP path."
            ) from exc
        return digest.hexdigest()
    finally:
        temporary.unlink()
