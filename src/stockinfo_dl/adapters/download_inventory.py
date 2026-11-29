"""Validate staged batch files against the actual disclosure request."""

from pathlib import Path, PurePath, PureWindowsPath
import re
from typing import Any, List, Optional, Tuple

from ..domain import constants as C
from ..domain.disclosure_matching import matches_excluded, matches_keywords
from ..domain.models import DownloadRequest, VerificationIssue, VerificationResult


def subdir_components(save_subdir: str) -> Tuple[str, ...]:
    """Split a declared relative sub-directory into path components.

    Both POSIX ``/`` and Windows ``\\`` separators are accepted so a config
    written on either platform keeps working.  Parent references and absolute
    paths are rejected: the downloader may only ever write *below* the company
    directory, and silently normalising ``..`` away would hide a configuration
    error.
    """
    if not isinstance(save_subdir, str) or not save_subdir.strip():
        raise ValueError("save_subdir must be non-empty text")
    raw = save_subdir.strip()
    if raw.startswith(("/", "\\")) or re.match(r"^[A-Za-z]:", raw):
        raise ValueError(f"save_subdir must be relative: {save_subdir!r}")
    parts = tuple(part for part in re.split(r"[\\/]+", raw) if part not in ("", "."))
    if not parts:
        raise ValueError(f"save_subdir has no usable component: {save_subdir!r}")
    if any(part == ".." for part in parts):
        raise ValueError(f"save_subdir must not contain '..': {save_subdir!r}")
    return parts


def path_is_within_subdir(
    path: Any,
    save_subdir: str,
    *,
    case_sensitive: Optional[bool] = None,
) -> bool:
    """True when ``path``'s parent chain ends with ``save_subdir``.

    Matching is by whole components, never by substring: ``raw/prospectus``
    and ``raw/prospectus-extra`` are different scopes.  ``path`` may be a
    ``PurePosixPath``/``PureWindowsPath`` so both platform semantics stay
    testable on one machine; the default case sensitivity follows the path
    flavour (Windows is case-insensitive, POSIX is not).
    """
    candidate = path if isinstance(path, PurePath) else Path(path)
    expected = subdir_components(save_subdir)
    actual = tuple(str(part) for part in candidate.parent.parts)
    if len(actual) < len(expected):
        return False
    tail = actual[-len(expected) :]
    if case_sensitive is None:
        case_sensitive = not isinstance(candidate, PureWindowsPath)
    if case_sensitive:
        return tail == expected
    return tuple(part.casefold() for part in tail) == tuple(
        part.casefold() for part in expected
    )


def verify_downloads(
    request: DownloadRequest,
    downloaded: List[str],
    failures: Optional[List[Tuple[str, str]]] = None,
) -> VerificationResult:
    """Verify downloaded files match the request's declared scope.

    Returns a machine-readable outcome.  ``ok=False`` means the caller must
    not report success: a missing/too-small file, a keyword that does not
    match, an excluded keyword that was downloaded anyway, a file outside
    the declared sub-directory, or simply zero files.
    """
    issues: List[VerificationIssue] = []

    # A candidate the owner already failed to fetch is not a success, even
    # when the other candidates downloaded fine.  Without this the result
    # could be green while logs/failed_downloads.json recorded a real gap.
    for title, reason in failures or ():
        issues.append(
            VerificationIssue(
                "download_failed", f"Candidate failed: {title} ({reason})"
            )
        )

    # An empty result is only positive when the announcement API confirmed
    # it (that path returns before verification).  Anything else is a
    # silent-green risk the historical code used to hide.
    if not downloaded:
        issues.append(VerificationIssue("no_files", "No files were downloaded"))

    for fpath in downloaded:
        path = Path(fpath)

        # 1. Check file exists and is valid size
        if not path.exists():
            issues.append(
                VerificationIssue("file_missing", f"File missing: {path.name}")
            )
            continue
        if path.stat().st_size <= C.MIN_FILE_SIZE:
            issues.append(
                VerificationIssue(
                    "file_too_small",
                    f"File too small (likely failed): {path.name}",
                )
            )
            continue

        # 2. Check filename matches allowed_keywords (if specified)
        stem = path.stem  # filename without extension
        if request.allowed_keywords and not matches_keywords(
            stem, request.allowed_keywords
        ):
            issues.append(
                VerificationIssue(
                    "keyword_mismatch",
                    f"File '{stem}' does not match any allowed keyword: "
                    f"{request.allowed_keywords}",
                )
            )

        # 3. Check filename does NOT match excluded_keywords
        if request.excluded_keywords and matches_excluded(
            stem, request.excluded_keywords
        ):
            issues.append(
                VerificationIssue(
                    "excluded_keyword_present",
                    f"File '{stem}' matches excluded keyword but was "
                    f"downloaded anyway: {request.excluded_keywords}",
                )
            )

        # 4. Check the file sits inside the declared relative sub-directory
        if request.save_subdir and not path_is_within_subdir(
            path, request.save_subdir
        ):
            issues.append(
                VerificationIssue(
                    "unexpected_directory",
                    f"File '{path.name}' is in unexpected directory: "
                    f"{path.parent} (expected subpath: {request.save_subdir})",
                )
            )

    return VerificationResult(ok=not issues, issues=tuple(issues))
