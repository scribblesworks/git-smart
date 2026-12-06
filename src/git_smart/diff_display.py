"""Presentation-only unified diffs. Repository text never supplies ANSI codes."""

import re
from difflib import SequenceMatcher

from .git import decode

COLORS = {"old": "red", "new": "green", "frag": "cyan", "meta": "bold"}
FALLBACK = {"old": "\x1b[31m", "new": "\x1b[32m", "frag": "\x1b[36m",
            "meta": "\x1b[1m", "support": "\x1b[2m"}
RESET = "\x1b[0m"
SGR = re.compile(r"\x1b\[[0-9;]*m")
WORDS = re.compile(r"[^\W\d_]+|\d+|\s+|[^\w\s]|_")
HEADERS = ("diff --git ", "--- ", "+++ ")
METADATA = ("index ", "similarity index ", "dissimilarity index ", "rename from ", "rename to ",
            "copy from ", "copy to ", "new file mode ", "deleted file mode ", "old mode ",
            "new mode ", "Binary files ", "GIT binary patch", "\\ No newline")


def palette(repo):
    result = {"support": FALLBACK["support"]}
    for name, default in COLORS.items():
        value = decode(repo.git("config", "--get-color", f"color.diff.{name}", default, check=False))
        result[name] = value if SGR.fullmatch(value) else FALLBACK[name]
    return result


def word_spans(old, new):
    """Compare bounded token sequences. Keep dissimilar lines in standard form."""
    if max(len(old), len(new)) > 1500:
        return None
    left, right = WORDS.findall(old), WORDS.findall(new)
    if max(len(left), len(right)) > 240:
        return None
    matcher = SequenceMatcher(None, left, right, autojunk=False)
    if matcher.ratio() < 0.35:
        return None
    spans = matcher.get_opcodes()
    return ([("".join(left[a:b]), op != "equal") for op, a, b, _, _ in spans],
            [("".join(right[c:d]), op != "equal") for op, _, _, c, d in spans])


def classified(text):
    in_hunk = binary = False
    for line in text.split("\n"):
        if line.startswith("diff --git "):
            in_hunk = binary = False
        if binary:
            continue
        if line.startswith("@@"):
            in_hunk = True
            role = "frag"
        elif in_hunk and line.startswith(("-", "+")):
            role = "old" if line[0] == "-" else "new"
        elif line.startswith(HEADERS):
            role = "meta"
        elif line.startswith(METADATA):
            role = "support"
        else:
            role = ""
        binary = line == "GIT binary patch"
        yield line, role


def render(text, colors=None, *, word=False):
    lines = list(classified(text))
    if colors is None:
        return "\n".join(line for line, _ in lines)
    spans = {}
    if word:
        index = 0
        while index < len(lines):
            start = index
            while index < len(lines) and lines[index][1] == "old":
                index += 1
            first_new = index
            while index < len(lines) and lines[index][1] == "new":
                index += 1
            # Pair adjacent replacement runs only when alignment is unambiguous.
            if first_new - start == index - first_new:
                for old, new in zip(range(start, first_new), range(first_new, index)):
                    pieces = word_spans(lines[old][0][1:], lines[new][0][1:])
                    if pieces:
                        spans[old], spans[new] = pieces
            if index == start:
                index += 1
    output = []
    for index, (line, role) in enumerate(lines):
        base = colors.get(role, "")
        if index in spans:
            line = line[0] + "".join("\x1b[1;4m" + text + RESET + base if changed and text else text
                                     for text, changed in spans[index])
        output.append(base + line + (RESET if base else ""))
    return "\n".join(output)
