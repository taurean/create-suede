import os
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

from tests import places


class PlacesTest(unittest.TestCase):
    """The answer is always the one git itself would give, whether it was read from the disk or not."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = os.path.realpath(temp.name)
        self.repo = os.path.join(self.base, "demo")
        self.inside = os.path.join(self.repo, "docs")
        os.makedirs(self.inside)
        self.asked = mock.Mock(side_effect=places.git_run)
        self.git("init", "-q", self.repo)

    def git(self, *args):
        places.git_run(["git"] + list(args), cwd=self.repo, check=True, stdout=subprocess.DEVNULL)

    def assert_as_git_says(self, *folders):
        def said(run, question, folder):
            answer = run(question, cwd=folder, stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True)
            return answer.returncode, answer.stdout, answer.stderr

        for folder in folders:
            for question in (places.TOP, places.SHARED):
                self.assertEqual(said(places.reading(self.asked), question, folder),
                                 said(places.git_run, question, folder), (question, folder))

    def test_a_repository_its_worktree_and_their_folders_need_no_process(self):
        self.git("-c", "user.name=Ada", "-c", "user.email=ada@example.com", "commit", "-q", "--allow-empty", "-m", "Start")
        worktree = os.path.join(self.repo, ".claude", "worktrees", "list")
        self.git("worktree", "add", "-q", worktree)
        os.mkdir(os.path.join(worktree, "docs"))
        linked = os.path.join(self.base, "linked")
        os.symlink(self.inside, linked)
        self.assert_as_git_says(self.repo, self.inside, worktree, os.path.join(worktree, "docs"), linked)
        self.asked.assert_not_called()

    def test_a_bare_repository_and_a_folder_of_gits_own(self):
        bare = os.path.join(self.base, "origin.git")
        self.git("init", "-q", "--bare", bare)
        self.assert_as_git_says(bare, os.path.join(bare, "refs"), os.path.join(self.repo, ".git"),
                                os.path.join(self.repo, ".git", "refs"))

    def test_a_repository_made_inside_another_is_found(self):
        self.assert_as_git_says(self.inside)
        self.git("init", "-q", self.inside)
        self.assert_as_git_says(self.inside)

    def test_a_folder_whose_repository_was_deleted_is_in_none(self):
        shutil.rmtree(os.path.join(self.repo, ".git"))
        self.assert_as_git_says(self.repo, self.inside)
        os.mkdir(os.path.join(self.repo, ".git"))
        self.assert_as_git_says(self.repo, self.inside)


if __name__ == "__main__":
    unittest.main()
