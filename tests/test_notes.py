import os
import unittest
from unittest import mock

from tests.mac import Mac, commit, git


class NotesTest(Mac):
    def test_each_change_that_merged_since_the_last_release_has_a_line_for_claude_too(self):
        self.assertEqual(self.suede("notes", "pantry"), ("No notes yet. Merging a task adds one.\n", 0))
        before = git(self.pantry, "rev-parse", "main")
        commit(self.pantry, "Add recipe search (#12)")
        commit(self.pantry, "Sort by date (#13)")
        git(self.pantry, "push", "-q", "origin", "main")
        # A colleague merged them: they are on origin, and not in this checkout.
        git(self.pantry, "reset", "-q", "--hard", before)
        git(self.pantry, "update-ref", "refs/remotes/origin/main", before)
        with mock.patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": "s", "SUEDE_ACTS_AS": "suede"}):
            self.assertEqual(self.suede("notes", "pantry"), ("- Sort by date (#13)\n- Add recipe search (#12)\n", 0))


if __name__ == "__main__":
    unittest.main()
