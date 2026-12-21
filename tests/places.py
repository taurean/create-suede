"""Remembers where git said a repository is. Suede asks that some 3,400 times in one run of the suite, always of a
repository that stays where it is, and each time starts a process."""
import os
import subprocess

QUESTIONS = (["git", "rev-parse", "--show-toplevel"],
             ["git", "rev-parse", "--path-format=absolute", "--git-common-dir"])
MAKES_A_REPOSITORY = {"init", "clone", "worktree"}
git_run = subprocess.run


def still_there(question, answer):
    place = answer.stdout.rstrip("\n")
    return os.path.exists(os.path.join(place, ".git") if question == QUESTIONS[0] else place)


def remembering(run):
    """`subprocess.run` as `run` does it, except that a question git has answered for a folder is not asked again
    until a repository is made, or the one in the answer is gone."""
    answers = {}

    def run_or_remember(command, *args, **kwargs):
        if command not in QUESTIONS:
            if isinstance(command, list) and MAKES_A_REPOSITORY.intersection(command):
                answers.clear()
            return run(command, *args, **kwargs)
        asked = (kwargs.get("cwd") or os.getcwd(), command[-1], os.environ["PATH"])
        if asked not in answers or not still_there(command, answers[asked]):
            answer = run(command, *args, **kwargs)
            if answer.returncode != 0:
                return answer
            answers[asked] = answer
        return answers[asked]

    return run_or_remember
