"""Split Bootstrap YAML files into one file per top-level key.

Run it once on a local checkout of the Bootstrap Git repository:

    python -m nautobot_ssot.integrations.bootstrap.split_yaml global_settings.yml develop.yml

Each file is split into a subdirectory named after it, so `global_settings.yml` becomes
`global_settings/tenant.yml`, `global_settings/vlan.yml` and so on. Each new file contains only the
value of its key. The script splits the text directly instead of loading and re-dumping the YAML, so
comments and formatting are kept. Comment lines at column 0 directly above a key move with that key.
Anything before the first key goes into the first key's file.

The `-m` form imports the `nautobot_ssot` package, so it needs Nautobot and this app installed. Run
as a plain file with `python split_yaml.py`, the script needs only PyYAML. Keep this file free of
imports from Nautobot, Django or this app so that it can still run on its own.
"""

import argparse
import os
import re
import sys

import yaml

# Same value as constants.YAML_EXTENSIONS. It is repeated here so this script can run as a plain file.
YAML_EXTENSIONS = (".yml", ".yaml")
TOP_LEVEL_KEY = re.compile(r"^([A-Za-z_][A-Za-z0-9_-]*)[ \t]*:(?:[ \t]+(.*))?$")


class SplitError(Exception):
    """Raised when a file can't be split safely."""


def _is_comment(line):
    return line.lstrip().startswith("#")


def _is_content(line):
    return bool(line.strip()) and not _is_comment(line)


def _dedent(lines):
    """Remove the indentation shared by the content lines, keeping relative indentation."""
    indents = [len(line) - len(line.lstrip(" ")) for line in lines if _is_content(line)]
    width = min(indents, default=0)
    return [line[min(width, len(line) - len(line.lstrip(" "))) :] for line in lines]


def _strip_blank_edges(lines):
    while lines and not lines[0].strip():
        lines.pop(0)
    while lines and not lines[-1].strip():
        lines.pop()
    return lines


def _section_starts(lines, key_lines):
    """Return the first line of each key's section.

    Comment lines at column 0 directly above a key belong to that key, and anything before the first
    key belongs to the first key.
    """
    section_starts = []
    for begin in key_lines:
        while begin > 0 and lines[begin - 1].startswith("#"):
            begin -= 1
        section_starts.append(begin)
    section_starts[0] = 0
    return section_starts


def _value_text(head, key_line, body):
    """Return the text of one key's file from the lines above the key, the key line and the lines under it."""
    inline = (TOP_LEVEL_KEY.match(key_line).group(2) or "").strip()
    if inline and not inline.startswith("#"):
        # Keep an inline value such as `[]` or `|` as the first line, and keep the indented lines under it unchanged.
        body = [inline] + body
    else:
        # A comment after the key moves to its own line.
        body = ([inline] if inline else []) + _dedent(body)
    return "\n".join(_strip_blank_edges(head + body)) + "\n"


def split_text(text):
    """Split YAML text into a dict that maps each top-level key to the text of its value.

    Raises SplitError if the text isn't a mapping or the split files wouldn't load back to the same data.
    """
    original = yaml.safe_load(text)
    if not isinstance(original, dict):
        raise SplitError("the file does not contain a mapping of keys")

    lines = text.splitlines()
    key_lines = [index for index, line in enumerate(lines) if TOP_LEVEL_KEY.match(line)]
    if not key_lines:
        raise SplitError("no top-level keys found")

    section_starts = _section_starts(lines, key_lines)
    section_ends = section_starts[1:] + [len(lines)]
    sections = {}
    for begin, key_line, end in zip(section_starts, key_lines, section_ends):
        key = TOP_LEVEL_KEY.match(lines[key_line]).group(1)
        if key in sections:
            raise SplitError(f"`{key}` appears more than once")
        sections[key] = _value_text(lines[begin:key_line], lines[key_line], lines[key_line + 1 : end])

    parsed = {key: yaml.safe_load(content) for key, content in sections.items()}
    if parsed != original:
        raise SplitError("the split files would not load back to the same data")
    return sections


def split_file(path, remove=False):
    """Split one YAML file into a subdirectory of per-key files and return the paths written."""
    stem, extension = os.path.splitext(path)
    if extension not in YAML_EXTENSIONS:
        raise SplitError(f"{path} is not a .yml or .yaml file")
    with open(path, "r", encoding="utf-8") as file:
        text = file.read()
    try:
        sections = split_text(text)
    except (SplitError, yaml.YAMLError) as err:
        raise SplitError(f"{path}: {err}") from err

    existing = [
        os.path.join(stem, key + ext)
        for key in sections
        for ext in YAML_EXTENSIONS
        if os.path.exists(os.path.join(stem, key + ext))
    ]
    if existing:
        raise SplitError(f"{path}: refusing to overwrite existing files: {', '.join(existing)}")

    os.makedirs(stem, exist_ok=True)
    written = []
    for key, content in sections.items():
        target = os.path.join(stem, key + extension)
        with open(target, "w", encoding="utf-8") as file:
            file.write(content)
        written.append(target)
    if remove:
        os.remove(path)
    return written


def main(argv=None):
    """Run the script and return the exit code."""
    parser = argparse.ArgumentParser(
        description="Split Bootstrap YAML files such as global_settings.yml into one file per top-level key.",
    )
    parser.add_argument("paths", nargs="+", help="YAML files to split, for example global_settings.yml develop.yml")
    parser.add_argument("--remove", action="store_true", help="delete each original file after it is split")
    args = parser.parse_args(argv)

    status = 0
    for path in args.paths:
        try:
            written = split_file(path, remove=args.remove)
        except (OSError, SplitError) as err:
            print(f"Error: {err}", file=sys.stderr)
            status = 1
            continue
        for target in written:
            print(f"Wrote {target}")
        if args.remove:
            print(f"Removed {path}")
        else:
            print(f"Remove {path} before running the job. The job fails if the file and the directory both exist.")
    return status


if __name__ == "__main__":
    sys.exit(main())
