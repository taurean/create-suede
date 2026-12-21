import os
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

from tests import places

TOP, SHARED = places.QUESTIONS


class PlacesTest(unittest.TestCase):
    """The answer is always the one git itself would give, whether it was remembered or not."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.repo = os.path.join(os.path.realpath(temp.name), "demo")
        self.inside = os.path.join(self.repo, "docs")
        os.makedirs(self.inside)
        self.asked = mock.Mock(side_effect=places.git_run)
        self.run = places.remembering(self.asked)
        self.git("init", "-q", self.repo)

    def git(self, *args):
        self.run(["git"] + list(args), cwd=os.path.dirname(self.repo), check=True, stdout=subprocess.DEVNULL)

    def answer(self, question, folder):
        return self.run(question, cwd=folder, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True)

    def test_git_is_asked_once_for_each_folder(self):
        self.asked.reset_mock()
        self.assertEqual([self.answer(TOP, self.inside).stdout for _ in range(3)], [self.repo + "\n"] * 3)
        self.assertEqual(self.answer(SHARED, self.inside).stdout, os.path.join(self.repo, ".git") + "\n")
        self.assertEqual(self.asked.call_count, 2)

    def test_a_repository_made_inside_another_is_found(self):
        self.answer(TOP, self.inside)
        self.git("init", "-q", self.inside)
        self.assertEqual(self.answer(TOP, self.inside).stdout, self.inside + "\n")

    def test_a_folder_whose_repository_was_deleted_is_in_none(self):
        self.answer(TOP, self.inside)
        self.answer(SHARED, self.inside)
        shutil.rmtree(os.path.join(self.repo, ".git"))
        self.assertNotEqual(self.answer(TOP, self.inside).returncode, 0)
        self.assertNotEqual(self.answer(SHARED, self.inside).returncode, 0)


if __name__ == "__main__":
    unittest.main()
