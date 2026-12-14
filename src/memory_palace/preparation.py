"""Pipeline composition for deterministic Codex Capture preparation."""

from __future__ import annotations

from os import PathLike

from .codex_normalizer import normalize_capture
from .contracts import Window
from .segmenter import segment


def prepare_codex_capture(
    path: str | PathLike[str],
    *,
    start_line: int = 1,
    start_ordinal: int | None = None,
    soft_target_chars: int = 60_000,
    fork_cutoff: int | None = None,
    cursor_mode: str = "line",
) -> list[Window]:
    """Prepare a Codex Capture JSONL file into segmented windows.

    This is the narrow composition interface that combines normalization
    and segmentation without duplicating their logic.

    Args:
        path: Path to the Codex Capture JSONL file
        start_line: First source line to include (inclusive)
        start_ordinal: Skip records at or below this Codex ordinal
        soft_target_chars: Target character count per window
        fork_cutoff: Optional explicit fork ordinal; omitted means resolve
            from the project-local fork registry
        cursor_mode: ``ordinal`` or ``line``; stamped onto each Window

    Returns:
        List of windows, each containing messages and metadata

    Raises:
        NormalizationError: If JSONL parsing fails
        ValueError: If start_line < 1
    """
    messages = normalize_capture(
        path,
        start_line=start_line,
        start_ordinal=start_ordinal,
        fork_cutoff=fork_cutoff,
    )
    return segment(
        messages,
        start_line=start_line,
        soft_target_chars=soft_target_chars,
        cursor_mode=cursor_mode,
    )
