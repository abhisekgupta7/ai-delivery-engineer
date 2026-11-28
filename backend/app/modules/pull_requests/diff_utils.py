import re


HUNK_PATTERN = re.compile(
    r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@"
)


def extract_added_lines(patch: str | None) -> dict[int, str]:
    """Return added PR line numbers and exact source text."""
    if not patch:
        return {}

    added_lines: dict[int, str] = {}
    current_new_line: int | None = None

    for line in patch.splitlines():
        if line.startswith("@@"):
            match = HUNK_PATTERN.match(line)
            current_new_line = int(match.group(1)) if match else None
            continue

        if current_new_line is None:
            continue
        if line.startswith(("+++", "---", "\\")):
            continue
        if line.startswith("+"):
            added_lines[current_new_line] = line[1:]
            current_new_line += 1
        elif line.startswith("-"):
            continue
        else:
            current_new_line += 1

    return added_lines
