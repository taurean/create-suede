import os
import re
import unittest

SKILLS = os.path.join(os.path.dirname(__file__), "..", "plugin", "skills")

LINK = re.compile(r"\]\(([^)#\s]+\.md)\)")


def skill_files():
    for folder, _, names in os.walk(SKILLS):
        for name in names:
            if name.endswith(".md"):
                yield os.path.join(folder, name)


def frontmatter(path):
    with open(path) as f:
        text = f.read()
    if not text.startswith("---\n"):
        return {}
    block = text[4:].split("\n---\n", 1)[0]
    fields = {}
    for line in block.splitlines():
        key, sep, value = line.partition(":")
        if sep:
            fields[key.strip()] = value.strip()
    return fields


class SkillFilesTest(unittest.TestCase):
    def test_every_skill_declares_its_name_and_description(self):
        for path in skill_files():
            if os.path.basename(path) != "SKILL.md":
                continue
            folder = os.path.basename(os.path.dirname(path))
            with self.subTest(skill=folder):
                fields = frontmatter(path)
                self.assertTrue(fields, f"{path} does not open with frontmatter")
                self.assertEqual(fields.get("name"), folder)
                self.assertTrue(fields.get("description"), f"{path} has no description")

    def test_every_relative_md_link_opens(self):
        for path in skill_files():
            with open(path) as f:
                targets = LINK.findall(f.read())
            for target in targets:
                if "://" in target:
                    continue
                with self.subTest(file=os.path.relpath(path, SKILLS), link=target):
                    resolved = os.path.join(os.path.dirname(path), target)
                    self.assertTrue(os.path.isfile(resolved), f"{target} in {path} points at no file")


if __name__ == "__main__":
    unittest.main()
