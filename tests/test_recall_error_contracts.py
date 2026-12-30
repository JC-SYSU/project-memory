"""Recall query-group validation and error-code mapping."""

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from memory_palace import recall_snapshot_branch as branch  # noqa: E402
from memory_palace.recall_common import normalize_query_groups  # noqa: E402
from memory_palace.session_snapshot_recall import SnapshotNotReady, SnapshotRecallError  # noqa: E402


class RecallErrorContractTests(unittest.TestCase):
    def test_query_group_validation_messages(self):
        cases = (
            (["a", "b", "c"], "recall_or_groups_require_exactly_4_groups"),
            (["a", "b", "c", "d", "e"], "recall_or_groups_require_exactly_4_groups"),
            (["a", 1, "c", "d"], "recall_or_groups_all_must_be_strings"),
            (["a", "   ", "c", "d"], "recall_or_groups_empty_after_strip"),
            (["Alpha", " alpha ", "c", "d"], "recall_or_groups_duplicate_after_casefold"),
        )
        for groups, expected in cases:
            with self.subTest(groups=groups), self.assertRaisesRegex(ValueError, expected):
                normalize_query_groups(groups)

    def test_search_maps_snapshot_errors_to_stable_codes(self):
        paths = SimpleNamespace(project_path="/tmp/project")
        groups = ["a", "b", "c", "d"]
        with patch.object(branch, "recall", side_effect=SnapshotNotReady("not_ready")):
            with self.assertRaisesRegex(RuntimeError, r"^snapshot_not_ready; retry$"):
                branch.search(paths, groups)
        with patch.object(branch, "recall", side_effect=SnapshotRecallError("boom")):
            with self.assertRaisesRegex(RuntimeError, r"^memory_recall_unavailable$"):
                branch.search(paths, groups)


if __name__ == "__main__":
    unittest.main()
