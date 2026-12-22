"""The steps of `suede move` that write Suede's files and records."""
import json
import os
import tempfile
import unittest
from unittest import mock

from suede import audit, cli, lib
from tests.tangled import WithTangled, commit, git

BY_THE_PERSON = {"CLAUDE_CODE_SESSION_ID": ""}


class FilesTest(unittest.TestCase):
    """What a project gets for Tangled, by what it has."""

    def files_for(self, contract=None, **files):
        with tempfile.TemporaryDirectory() as folder:
            if contract is not None:
                files["suede.json"] = contract
            for name, text in files.items():
                with open(os.path.join(folder, name), "w") as handle:
                    handle.write(text)
            with mock.patch.dict(os.environ, BY_THE_PERSON):
                cli.main(["move-files", folder, "--project", "pantry"])
            return {path: lib.read_if_there(os.path.join(folder, path)) for path in (
                "suede.json", ".gitignore", ".suede/checks.py", ".tangled/workflows/suede-ci.yml")}

    def test_a_project_without_any_gets_them_all_under_the_name_it_has(self):
        files = self.files_for()
        self.assertEqual(json.loads(files["suede.json"])["project"], "pantry")
        self.assertIn("branch: main", files[".tangled/workflows/suede-ci.yml"])
        self.assertIn("def ci(", files[".suede/checks.py"])
        self.assertEqual(files[".gitignore"], ".claude/worktrees/\n")

    def test_a_contract_that_names_github_no_longer_does_and_is_otherwise_as_it_was(self):
        for written, wanted in (
                ('{\n\t"host": "github",\n\t"project": "larder"\n}\n', '{\n\t"project": "larder"\n}\n'),
                ('{\n\t"project": "larder",\n\t"host": "github"\n}\n', '{\n\t"project": "larder"\n}\n'),
                ('{"host": "github"}\n', '{"project": "pantry"}\n'),
                ('{\n  "cloud": false\n}\n', '{\n  "project": "pantry",\n  "cloud": false\n}\n')):
            with self.subTest(written):
                text = self.files_for(written)["suede.json"]
                self.assertEqual(json.loads(text), json.loads(wanted))
                self.assertEqual("\t" in text, "\t" in written)


class MovedTest(WithTangled):
    def test_the_setup_commit_is_no_news_to_the_audit(self):
        audit.mark(lib.root_key(self.repo), git(self.repo, "rev-parse", "HEAD"))
        commit(self.repo, "suede.json", '{"project": "pantry"}\n', "Set up Suede on Tangled")
        git(self.repo, "push", "-q", "origin", "main")
        with self.as_ada():
            cli.main(["moved", self.repo])
        audit.run(self.repo)
        self.assertEqual(self.on_tangled()["tickets"], {})


if __name__ == "__main__":
    unittest.main()
