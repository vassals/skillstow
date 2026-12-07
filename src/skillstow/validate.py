"""Validate skill metadata and local references against the files that ship."""

from __future__ import annotations

import posixpath
import re
from collections.abc import Iterator
from itertools import chain
from urllib.parse import unquote, urlsplit

import yaml
from markdown_it import MarkdownIt
from yaml.events import AliasEvent
from yaml.nodes import MappingNode, ScalarNode

from .artifact import Bundle, BundleError, folded

MARKDOWN = MarkdownIt("commonmark", {"html": True})
# Parse even file: or other blocked schemes; we inspect links and never render HTML.
MARKDOWN.validateLink = lambda _url: True
RESOURCE = re.compile(r"(?:scripts|references|assets|examples|templates)/[\w./-]+\Z")
MAX_DOC_BYTES = 512 * 1024
MAX_FRONTMATTER = 32 * 1024


class SkillLoader(yaml.SafeLoader):
    """Disallow aliases and duplicate keys in skill metadata."""

    def compose_node(self, parent, index):
        if self.check_event(AliasEvent):
            event = self.peek_event()
            raise yaml.YAMLError(
                f"YAML aliases are not supported (line {event.start_mark.line + 1})"
            )
        return super().compose_node(parent, index)

    def construct_mapping(self, node, deep=False):
        mapping = super().construct_mapping(node, deep=deep)
        if len(node.value) != len(mapping):
            raise yaml.YAMLError("Duplicate YAML mapping key")
        return mapping


def skill_body(text: str, folder: str) -> tuple[str, int, tuple[str, int] | None]:
    lines = text.splitlines(keepends=True)
    if not lines or lines[0].rstrip("\r\n") != "---":
        raise BundleError(
            "FRONTMATTER", "SKILL.md must start with a YAML frontmatter block.", "SKILL.md", 1
        )
    closing = next((i for i in range(1, len(lines)) if lines[i].rstrip("\r\n") == "---"), None)
    if closing is None:
        raise BundleError(
            "FRONTMATTER", "The YAML frontmatter has no closing delimiter.", "SKILL.md", 1
        )
    source = "".join(lines[1:closing])
    if len(source.encode("utf-8")) > MAX_FRONTMATTER:
        raise BundleError("FRONTMATTER", "YAML frontmatter exceeds 32 KiB.", "SKILL.md", 1)
    marks: dict[str, int] = {}
    loader = None
    try:
        loader = SkillLoader(source)
        node = loader.get_single_node()
        if isinstance(node, MappingNode):
            marks = {
                key.value: key.start_mark.line + 2
                for key, _value in node.value
                if isinstance(key, ScalarNode)
            }
        meta = loader.construct_document(node) if node is not None else None
    except (yaml.YAMLError, RecursionError, ValueError) as exc:
        # Avoid echoing raw metadata into a CI log.
        mark = getattr(exc, "problem_mark", None)
        line = mark.line + 2 if mark is not None else 2
        raise BundleError(
            "FRONTMATTER", "Invalid YAML, a duplicate key, or an alias.", "SKILL.md", line
        ) from exc
    finally:
        if loader is not None:
            loader.dispose()
    if not isinstance(meta, dict):
        raise BundleError("FRONTMATTER", "Expected a YAML mapping.", "SKILL.md", 2)
    if meta.get("name") != folder:
        raise BundleError(
            "SKILL_NAME",
            f"The name field must match the folder ({folder!r}).",
            "SKILL.md",
            marks.get("name", 2),
        )
    description = meta.get("description")
    if not isinstance(description, str) or not description.strip() or len(description) > 1024:
        raise BundleError(
            "DESCRIPTION",
            "Set a non-blank description of at most 1,024 characters.",
            "SKILL.md",
            marks.get("description", 2),
        )
    bundled_license = meta.get("license")
    if not isinstance(bundled_license, str) or not (
        "/" in bundled_license
        or re.fullmatch(r"(?:LICEN[CS]E|COPYING)(?:\.[\w-]+)?", bundled_license, re.I)
    ):
        bundled_license = None
    body = "".join(lines[closing + 1 :])
    if not body.strip():
        raise BundleError(
            "EMPTY_SKILL",
            "SKILL.md has no instructions below the frontmatter.",
            "SKILL.md",
            closing + 2,
        )
    return body, closing + 1, (bundled_license, marks["license"]) if bundled_license else None


def references(text: str) -> Iterator[tuple[str, int, bool]]:
    """Yield rendered links, images and literal inline resource paths, with block lines."""
    for token in MARKDOWN.parse(text):
        if token.type != "inline" or token.map is None:
            continue
        for child in token.children or ():
            if child.type in ("link_open", "image"):
                url = child.attrGet("href" if child.type == "link_open" else "src")
                if url is not None:
                    yield url, token.map[0] + 1, False
            elif child.type == "code_inline" and RESOURCE.fullmatch(child.content):
                yield child.content, token.map[0] + 1, True


def reference_path(source: str, target: str, literal: bool) -> tuple[str, list[str]] | None:
    """Return the resolved path and intermediate directories that must also ship.

    Return None for a non-local link; an empty path indicates invalid syntax or
    an attempted escape. Keep intermediate directories so `wrong/../a.md`
    can't silently pass just because `a.md` exists.
    """
    if literal:
        path = target
    else:
        try:
            url = urlsplit(target)
            if url.scheme and url.scheme.lower() != "file" and len(url.scheme) > 1:
                return None  # External schemes are never fetched.
            if not url.scheme and url.netloc and target.startswith("//"):
                return None  # Protocol-relative external URL.
            if url.scheme or url.netloc:
                return "", []
            path = unquote(url.path, errors="strict")
        except (ValueError, UnicodeError):
            return "", []
    if not path:
        return None  # Same-document fragment or query.
    if path.startswith("/") or "\\" in path or any(ord(c) < 32 for c in path):
        return "", []
    parent = posixpath.dirname(source)
    pieces = parent.split("/") if parent else []
    intermediate = []
    segments = path.split("/")
    for i, segment in enumerate(segments):
        if segment in ("", "."):
            continue
        if segment == "..":
            if not pieces:
                return "", []
            pieces.pop()
        else:
            pieces.append(segment)
            if i < len(segments) - 1:
                intermediate.append("/".join(pieces))
    return "/".join(pieces) or ".", intermediate


def validate(bundle: Bundle) -> list[BundleError]:
    """Return actionable diagnostics without reading beyond the bundle inventory."""
    files = bundle.files
    lookup = {folded(path): path for path in files}
    directories = {"."}
    for path in files:
        directory = posixpath.dirname(path)
        while directory:
            key = folded(directory)
            if key in lookup:
                break
            lookup[key] = directory
            directories.add(directory)
            directory = posixpath.dirname(directory)
    lookup["."] = "."
    if "SKILL.md" not in files:
        name = lookup.get(folded("SKILL.md"))
        detail = f" Rename {name!r} to SKILL.md." if name else ""
        return [BundleError("MISSING_SKILL", "Expected SKILL.md at the skill root." + detail)]

    errors = []
    for path in sorted(files, key=lambda p: (p != "SKILL.md", p)):
        if not path.lower().endswith(".md"):
            continue
        data = files[path].data
        if len(data) > MAX_DOC_BYTES:
            errors.append(BundleError("DOC_LIMIT", "Markdown file exceeds 512 KiB.", path))
            continue
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            errors.append(BundleError("TEXT_ENCODING", "Markdown must be UTF-8.", path))
            continue
        offset = 0
        license_path = None
        if path == "SKILL.md":
            try:
                text, offset, license_path = skill_body(text, bundle.name)
            except BundleError as exc:
                errors.append(exc)
                continue
        refs = references(text)
        if license_path:
            license_target, license_line = license_path
            refs = chain([(license_target, license_line - offset, True)], refs)
        seen: set[tuple[str, int, str]] = set()
        for target, lineno, literal in refs:
            reference = reference_path(path, target, literal)
            if reference is None:
                continue
            resolved, intermediate = reference
            line = lineno + offset
            if not resolved:
                issue = BundleError(
                    "OUTSIDE_BUNDLE", f"Reference is not bundle-relative: {target!r}.", path, line
                )
            else:
                actual = lookup.get(folded(resolved))
                if actual == resolved:
                    bad_dir = next((name for name in intermediate if name not in directories), None)
                    if bad_dir is None:
                        continue
                    issue = BundleError(
                        "MISSING_DIRECTORY",
                        f"Reference uses {bad_dir!r}, which is not a bundled directory.",
                        path,
                        line,
                    )
                elif actual is not None:
                    issue = BundleError(
                        "REFERENCE_CASE",
                        f"{resolved!r} is spelled {actual!r} in the bundle.",
                        path,
                        line,
                    )
                else:
                    issue = BundleError(
                        "MISSING_REFERENCE", f"{resolved!r} is not in the bundle.", path, line
                    )
            key = (issue.code, line, str(issue))
            if key not in seen:
                seen.add(key)
                errors.append(issue)
                if len(errors) >= 100:
                    errors.append(BundleError("DIAGNOSTIC_LIMIT", "Stopped after 100 diagnostics."))
                    return errors
    return errors
