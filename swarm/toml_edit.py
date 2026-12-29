"""Editing TOML without losing its comments."""

import json
import os
import re
import tempfile
import tomllib
from pathlib import Path

HEADER = re.compile(r"^\[[^\[].*?\]\s*(#.*)?$")
VALUE = r'(?:"(?:[^"\\]|\\.)*"|\[[^\]\n]*\]|[^#\s]+)'
# An absent optional setting already means its default.
DEFAULTS = {
    "fallback_to_api_key": False,
    "model": "",
    "then": "",
    "instructions": "",
    "next": [],
}


def literal(value) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, list):
        return "[" + ", ".join(map(literal, value)) + "]"
    if isinstance(value, str):
        # JSON allows this character unescaped; TOML does not.
        text = json.dumps(value, ensure_ascii=False)
        return text.replace("\x7f", "\\u007f")
    return repr(value)


def is_blank(line: str) -> bool:
    return not line.strip() or line.startswith("#")


def span(lines: list[str], section: str) -> tuple[int, int] | None:
    """Line numbers of a section's header and just after its last setting."""
    for start, line in enumerate(lines):
        if line.split("#")[0].strip() != f"[{section}]":
            continue
        end = start + 1
        while end < len(lines) and not HEADER.match(lines[end]):
            end += 1
        # Comments just above the next section belong to it.
        while end > start + 1 and is_blank(lines[end - 1]):
            end -= 1
        return start, end
    return None


def set_value(lines: list[str], section: str, key: str, value) -> None:
    found = span(lines, section)
    if not found:
        lines += ["", f"[{section}]", f"{key} = {literal(value)}"]
        return
    start, end = found
    pattern = re.compile(rf"^(\s*{re.escape(key)}\s*=\s*){VALUE}(\s*(#.*)?)$")
    for i in range(start + 1, end):
        if match := pattern.match(lines[i]):
            lines[i] = match[1] + literal(value) + match[2]
            return
    lines.insert(end, f"{key} = {literal(value)}")


def remove_section(lines: list[str], section: str) -> None:
    if found := span(lines, section):
        del lines[found[0] : found[1]]


def apply_values(
    lines: list[str], config: dict, section: str, values: dict
) -> None:
    """Set the values that differ, in the text and in what it should mean."""
    target = config
    for part in section.split("."):
        target = target.setdefault(part, {})
    for key, value in values.items():
        if target.get(key, DEFAULTS.get(key)) != value:
            set_value(lines, section, key, value)
            target[key] = value


def replace_tables(
    lines: list[str], config: dict, parent: str, tables: dict[str, dict]
) -> None:
    """Make [parent.*] exactly these tables."""
    old = config.pop(parent, {})
    for name, entry in old.items():
        if tables.get(name) != entry:
            remove_section(lines, f"{parent}.{name}")
    for name, entry in tables.items():
        if old.get(name) != entry:
            for key, value in entry.items():
                set_value(lines, f"{parent}.{name}", key, value)
    if tables:
        config[parent] = tables


def rewrite(
    text: str,
    changes: dict[str, dict],
    repositories: dict | None = None,
    removed: list[str] | None = None,
) -> str:
    """Apply changes, then prove the result means what was intended."""
    expected, lines = tomllib.loads(text), text.rstrip("\n").split("\n")
    for section in removed or []:
        remove_section(lines, section)
        parent, _, name = section.rpartition(".")
        del expected[parent][name]
    for section, values in changes.items():
        apply_values(lines, expected, section, values)
    if repositories is not None:
        replace_tables(lines, expected, "repositories", repositories)
    result = "\n".join(lines).rstrip() + "\n"
    try:
        safe = tomllib.loads(result) == expected
    except tomllib.TOMLDecodeError:
        safe = False
    if not safe:
        raise ValueError(
            "this file is written in a way the editor cannot change safely; "
            "edit it by hand"
        )
    return result


def replace_file(path: Path, text: str, mode: int) -> None:
    """Write a file so that readers see the old or the new one, never half."""
    handle, temporary = tempfile.mkstemp(
        dir=path.parent, prefix=path.name + "."
    )
    with os.fdopen(handle, "w") as out:
        out.write(text)
    os.chmod(temporary, mode)
    os.replace(temporary, path)
