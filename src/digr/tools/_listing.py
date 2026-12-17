"""The one compact, numbered file list every results-printing tool shares.

A result number has to mean the file printed beside it, because
``collect_search_results`` copies BY NUMBER. So the function that prints the
list is also the function that says what order it printed: ``render_files``
returns the text AND ``shown``, the ``(path, library)`` pairs in exactly the
order the numbers were handed out. A caller must save ``shown`` for
``collect_search_results`` -- never its own list. The printed order differs
from the ranked order whenever files from one folder are not neighbours in the
ranking, so saving the caller's list would make "copy number 7" copy a
different file from the one beside 7 on screen.
"""

import re
from dataclasses import dataclass

# Printed under every list, so the reader can rebuild a full path from what it sees.
COLLECT_HINT = (
    "A file's full path is the folder line above it plus its name. "
    "Use collect_search_results with the result numbers above and this list's "
    "search code to copy/move files to a folder."
)


def code_line(code: str) -> str:
    """The line that gives a list its code, worded the same in every tool."""
    return f"Search code: {code}"


# A drive letter ("C:\" or "C:/") or a network share ("\\server\...").
_WINDOWS_PATH = re.compile(r"^(?:[A-Za-z]:[\\/]|\\\\)")


@dataclass(frozen=True)
class ListedFile:
    """One file to print.

    ``detail`` is plain text supplied by the calling tool and printed after the
    name ("BPM: 172 ..."). It is the only per-file information the layout
    carries beyond the name, so a tool that has more to say about a file only
    has to fill it in.
    """

    path: str
    library_name: str
    detail: str = ""


def _split_path(path: str) -> tuple[str, str]:
    """Split ``path`` into (folder text ending in ONE separator, file name).

    Done on the text rather than through ``Path`` so the folder is printed
    exactly as it is on disk. A folder name can end in a space, and any
    normalising or stripping would silently change which folder the line names.
    The separator follows the path's own style, so a Windows path prints with
    backslashes whatever machine renders it.
    """
    if _WINDOWS_PATH.match(path):
        separator = "\\"
        path = path.replace("/", "\\")
    else:
        separator = "/"
    head, found, name = path.rpartition(separator)
    if not found:
        return "", name
    # ``head`` stops before the last separator, so putting one back gives
    # exactly one: a root-level file gives "/" (on Windows the drive, "C:", plus
    # a backslash), never a doubled one.
    # Nothing else is touched, least of all spaces.
    return head + separator, name


def _one_line(detail: str, path: str, name: str) -> str:
    """Squeeze ``detail`` onto one line and drop the file's own full path from it.

    A decode failure quotes the path it tried to open, which the folder line
    above has already given in full. Python quotes it with ``repr``, which
    doubles every backslash (a Windows path) and escapes a quote mark, so that
    spelling is replaced too.
    """
    cleaned = detail.replace(path, name).replace(repr(path)[1:-1], name)
    return " ".join(cleaned.split())


def render_files(
    files: list[ListedFile], start: int = 1
) -> tuple[str, list[tuple[str, str]]]:
    """Print ``files`` grouped by folder, numbered from ``start``.

    ``files`` arrive best-first. Folders are printed in the order of their
    best-ranked file and files keep their rank order inside a folder, so the
    printed order is a regrouping of the ranking, not a re-sort of it. Each
    folder is named once, with its full path, however often the ranking
    alternates between folders.

    Returns ``(text, shown)``. ``shown`` is the ``(path, library_name)`` pairs
    in the order they were numbered, ``start`` onwards.
    """
    groups: dict[tuple[str, str], list[tuple[ListedFile, str]]] = {}
    for listed in files:
        folder, name = _split_path(listed.path)
        groups.setdefault((listed.library_name, folder), []).append((listed, name))

    blocks: list[str] = []
    shown: list[tuple[str, str]] = []
    number = start
    for (library_name, folder), members in groups.items():
        lines = [f"[{library_name}] {folder}"]
        for listed, name in members:
            line = f"{number}. {name}"
            detail = _one_line(listed.detail, listed.path, name)
            if detail:
                line += f" | {detail}"
            lines.append(line)
            shown.append((listed.path, listed.library_name))
            number += 1
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks), shown


def showing(shown: int, total: int | None = None, at_least: bool = False) -> str:
    """The "showing N of M" wording, in one place.

    Always says the total, even when it equals ``shown``. ``at_least`` is for a
    search the time limit cut short, where the true total is unknown but at
    least this large.
    """
    if total is None:
        return f"showing {shown}"
    bound = f"at least {total}" if at_least else f"{total}"
    return f"showing {shown} of {bound}"
