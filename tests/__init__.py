import os
import subprocess
import sys
import tempfile

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "plugin", "scripts"))

# The repositories are thrown away, so git need not flush them to disk, tidy them up or copy its sample hooks in.
GIT_CONFIG = (("commit.gpgsign", "false"), ("core.fsync", "none"), ("maintenance.auto", "false"), ("gc.auto", "0"),
              ("receive.autogc", "false"), ("init.templateDir", ""))

os.environ.update(
    GIT_CONFIG_COUNT=str(len(GIT_CONFIG)),
    **{"GIT_CONFIG_%s_%d" % (part, index): text for index, setting in enumerate(GIT_CONFIG)
       for part, text in zip(("KEY", "VALUE"), setting)},
    PYTHONDONTWRITEBYTECODE="1",
    SUEDE_STATE_DIR=tempfile.mkdtemp(prefix="suede-test-state-"),
    # Whoever starts the suite takes the turn, so a test waits for one only when it clears this.
    SUEDE_TEST_TURN="1",
    SUEDE_PROJECTS=os.path.join(tempfile.mkdtemp(prefix="suede-test-projects-"), "projects.json"),
)

# The suite also runs inside Claude sessions and dispatched workers, whose marks would make every test one of theirs.
for mark in ("SUEDE_WORKER", "SUEDE_ACTS_AS", "CLAUDECODE", "CLAUDE_CODE_SESSION_ID", "TANGLED_STATE_DIR", "TANGLED_USER"):
    os.environ.pop(mark, None)

# A test must never label or read the owner's live Rex; tests that need `rex` put a fake on PATH.
os.environ.pop("REX_BIN_DIR", None)
os.environ.pop("REX_BLOCK", None)
os.environ["PATH"] = os.pathsep.join(folder for folder in os.environ["PATH"].split(os.pathsep)
                                     if not os.path.exists(os.path.join(folder, "rex")))

from suede import passes  # noqa: E402

# The suite also runs in a rogue-mode session, whose pass would have `dispatch`, `work` and `night start` refuse in
# every test. A program that a test starts from this checkout still sees the pass.
IN_ROGUE_MODE = sys.platform == "darwin" and passes.inside(os.getpid())
passes.FOLDER = tempfile.mkdtemp(prefix="suede-test-passes-")

from tests import places  # noqa: E402

subprocess.run = places.reading(places.git_run)
