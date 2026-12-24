"""`suede delegate`: what a Claude session in `@home` is told about a goal that a person hands over, and the session in
the background that a Claude session hands one to. The npm package's `suede` asks the person, and opens Claude with the
prompt that `--json` prints."""
import json
import os
from typing import List, NamedTuple, NoReturn, Optional, Tuple

from . import agents, cli, host, lib, overview, projects

SETTING = "delegate"
ASK, AUTO = "ask", "auto"
FROM_A_FILE = "The goal and its context"
STANDING_TEXT = os.path.join("templates", "delegate.md")
INTRODUCTION = ("`suede delegate` opened this session with a goal. Do what `suede.md` says under \"When `suede "
                "delegate` opened this session\".")
NO_HOST = "%s has no GitHub or Tangled remote, so no issue can be filed for it."
INSTALL_CLAUDE = "If `claude` is not installed: curl -fsSL https://claude.ai/install.sh | bash"


class Prompt(NamedTuple):
    text: str
    warnings: List[str]


def setting_of(name: str, checkout: str) -> Tuple[str, List[str]]:
    """Whether the project's issues are shown before they are filed, and what is wrong with how it says so."""
    value = (lib.load_contract(checkout) or {}).get(SETTING, ASK)
    if value in (ASK, AUTO):
        return value, []
    return ASK, ['%s: "%s" in its suede.json is %s, and can be "%s" or "%s". It counts as "%s".'
                 % (name, SETTING, json.dumps(value), ASK, AUTO, ASK)]


def is_on_no_host(checkout: str) -> bool:
    """Only the host tells an `origin` that is on neither. One that does not answer leaves it open."""
    if not overview.has_origin(checkout):
        return True
    try:
        host.open_issues(checkout, 1, overview.HOST_SECONDS)
    except host.NotOnHost:
        return True
    except host.Failure:
        return False
    return False


def about_one(name: str) -> Prompt:
    checkout = projects.listed(name)
    setting, warnings = setting_of(name, checkout)
    lines = ["Project: %s, in %s" % (name, lib.shown(checkout)),
             "Its `%s` setting is `%s`: %s" % (SETTING, setting, {
                 ASK: "show the issue, and file it only after a yes.",
                 AUTO: "after any costly faults, file the issue without showing it, and give its link."}[setting])]
    if is_on_no_host(checkout):
        lines.append(NO_HOST % name)
    return Prompt("\n".join(lines), warnings)


def about_any() -> Prompt:
    settings = {name: setting_of(name, checkout) for name, checkout in sorted(cli.read_projects().items())}
    chosen = [name for name, (setting, _) in settings.items() if setting == AUTO]
    says = ("Set to `auto`: %s. Every other project is `ask`." % ", ".join(chosen) if chosen
            else "No project is set to `auto`: every one is `ask`.")
    return Prompt("Project: more than one, or not sure\n" + says,
                  [warning for _, warnings in settings.values() for warning in warnings])


def prompt_for(project: Optional[str], answers: List[Tuple[Optional[str], str]]) -> Prompt:
    """Every way to hand a goal over gets its prompt here. `answers` has each question with its answer, word for word,
    and no question where the text came from a file or a pipe."""
    about = about_one(project) if project else about_any()
    said = "\n\n".join("## %s\n\n%s" % (question or FROM_A_FILE, answer) for question, answer in answers)
    standing = cli.read_text(os.path.join(cli.SOURCE_ROOT, STANDING_TEXT)).strip()
    return Prompt("%s\n\n%s\n\n%s\n\n---\n\n%s" % (INTRODUCTION, about.text, said, standing), about.warnings)


def nothing_started(why: str) -> NoReturn:
    cli.fail("%s. No session was started." % why)


def text_in(path: str) -> str:
    try:
        with open(os.path.expanduser(path), encoding="utf-8", newline="") as handle:
            text = handle.read()
    except OSError as error:
        nothing_started("cannot read %s: %s" % (path, error.strerror))
    except UnicodeDecodeError:
        nothing_started("%s is not text" % path)
    if "\0" in text:
        nothing_started("%s is not text" % path)
    if not text.strip():
        nothing_started("%s is empty" % path)
    return text


def start_at_home(project: Optional[str], prompt: str) -> None:
    """Starts a session in the background, in which the person answers when they open it."""
    folder, name = cli.home_checkout(), "delegate · %s" % (project or "not sure where")
    code, output = lib.run(["claude", "--bg", "-n", name, "--settings", json.dumps(agents.STAYS_IN_ITS_FOLDER), prompt],
                           cwd=folder, timeout=cli.START_SECONDS)
    if code != 0:
        cli.fail("could not start Claude in %s:\n%s\n%s" % (lib.shown(folder), lib.tail(output), INSTALL_CLAUDE))
    print("Started the session \"%s\" in %s. It waits there for the person.\n%s"
          % (name, lib.shown(folder), lib.tail(output)))


def cmd_delegate(args) -> None:
    if lib.in_claude_session():
        cli.refuse_in_worker("delegate")
    if args.answers is not None:
        answers = json.loads(args.answers)
    elif args.from_file is not None:
        answers = [(None, text_in(args.from_file))]
    else:
        nothing_started("the goal and its context are missing: pass them with --from <file>")
    prompt = prompt_for(args.project, answers)
    if args.json:
        print(json.dumps({"prompt": prompt.text, "warnings": prompt.warnings}))
        return
    print("".join(warning + "\n" for warning in prompt.warnings), end="")
    start_at_home(args.project, prompt.text)


def register(add) -> None:
    delegate = add("delegate", cmd_delegate, "hand a goal to a new session in `@home`, which waits for the person")
    delegate.add_argument("project", nargs="?", help="leave it out when it is more than one, or not sure")
    text = delegate.add_mutually_exclusive_group()
    text.add_argument("--from", dest="from_file", metavar="FILE", help="the goal and its context, word for word")
    text.add_argument("--answers", metavar="JSON", help="what the npm package's `suede` got: [[question, answer], ...]")
    delegate.add_argument("--json", action="store_true",
                          help="only print the prompt and what is wrong with a setting, for the npm package's `suede`")
