"""What `suede new` and `suede move` do on Tangled as the person, whose logins only the locked copy uses. The npm package
runs `suede on-tangled <what>` and reads the JSON that it prints."""
import contextlib
import json
import tempfile
from typing import Iterator, List, Optional, Tuple

from . import cli, git_access, identity, tangled, tangled_client, tangled_login, tangled_session
from .host_types import Failure, NoAccess, SignedOut

# Tangled's own, which runs a repository's CI. Without one that a repository names, nothing does.
SPINDLE = "spindle.tangled.network"
RUNNING = {"pending", "running", "blocked"}


def logins(_args) -> dict:
    """Those that hold, the newest first, or why there is none."""
    ended: Optional[SignedOut] = None
    found = []
    for login in tangled_session.logins():
        try:
            tangled.acting_did(login.did)
            found.append(_shown(login))
        except SignedOut as failure:
            ended = ended or failure
    if not found:
        raise ended or tangled_session.nobody_signed_in()
    return {"logins": found}


def login_of(args) -> dict:
    """The login of the account that the person named, which holds."""
    held, _ = _owner_and_others(args.owner)
    tangled.acting_did(held.did)
    return _shown(held)


def _owner_and_others(owner: str) -> Tuple[tangled_session.Login, List[tangled_session.Login]]:
    """The person's login as the owner, and the rest of theirs."""
    found = tangled_session.logins()
    held = next((each for each in found if owner in (each.did, each.handle)), None)
    if not held:
        raise _not_signed_in_as(owner)
    return held, [each for each in found if each is not held]


def _shown(login: tangled_session.Login) -> dict:
    return {"handle": login.handle, "did": login.did}


def _not_signed_in_as(owner: str) -> SignedOut:
    return SignedOut("you are not signed in as @%s. Run `suede login %s`" % (owner, owner))


def look_up(args) -> Optional[dict]:
    try:
        _, repository = tangled.reached(args.repository)
    except NoAccess:
        return None
    return {"path": repository.path, "url": repository.url, "has_spindle": repository.held.spindle is not None,
            "visibility": repository.held.visibility}


def create(args) -> dict:
    """`ci_trouble` says why no CI runs for a private repository yet, and what has it run."""
    owner, _, name = args.repository.partition("/")
    client = tangled_client.Client(tangled_session.acting(owner))
    if owner not in (client.session.did, client.session.held()["handle"]):
        raise _not_signed_in_as(owner)
    held = client.create(tangled_client.KNOT, name, args.visibility == "private", SPINDLE)
    trouble = None
    if held.is_private:
        try:
            client.refresh_lease(held)
            client.declare(held)
        except Failure as failure:
            trouble = "%s. To have CI run, choose the spindle again at %s" % (failure, tangled.ci_settings(args.repository))
    return {"path": args.repository, "url": "%s/%s" % (tangled.WEB, args.repository), "ci_trouble": trouble}


# The person's ssh key, which may be on another account of theirs than the owner's


def key_holder(args) -> dict:
    """Which account the key is on, as `state`: the `owner`, `another` of the person's, which `account` names, `nobody`
    that they are signed in as, or `unknown`. A login that has ended counts, because the key shows whose the account is."""
    owner, others = _owner_and_others(args.owner)
    with _folder_to_ask_from(args) as folder:
        ssh = _persons_ssh(folder)
        is_owners = tangled_login.is_on_account(owner.handle, ssh)
        if is_owners is False:
            return _other_holder(others, ssh)
    return {"state": "owner" if is_owners else "unknown"}


def key_taken_as(args) -> Optional[dict]:
    """For a new repository whose owner has the key: the account of the person's that has it too, when git may not push
    and so may count the key as that one's. Without one it is None, and the push that follows says what is wrong."""
    _, others = _owner_and_others(args.repository.split("/")[0])
    if not others:
        return None
    with _folder_to_ask_from(args) as folder:
        return _other_holder(others, _persons_ssh(folder)).get("account") \
            if _push_is_refused(folder, args.repository) else None


def let_in(args) -> dict:
    """Makes an account that has the key a collaborator, and takes that back when git still may not push. `state` is
    `added`, `removed`, or `stuck` when it could not be removed, for the reason in `why`. When git was not reached the
    account stays, because it is not known whether that helped."""
    client, repository = tangled.reached(args.repository)
    written = client.let_in(repository.held, args.did)
    with _folder_to_ask_from(args) as folder:
        if not _push_is_refused(folder, args.repository):
            return {"state": "added"}
    try:
        client.remove(repository.held, written)
    except Failure as failure:
        return {"state": "stuck", "why": str(failure)}
    return {"state": "removed"}


@contextlib.contextmanager
def _folder_to_ask_from(args) -> Iterator[str]:
    """The project, whose git settings may name an ssh command of its own, or an empty folder when there is none yet."""
    if args.checkout:
        yield args.checkout
        return
    with tempfile.TemporaryDirectory(prefix="suede-key-") as folder:
        yield folder


def _persons_ssh(folder: str) -> str:
    return git_access.environment(folder)["GIT_SSH_COMMAND"]


def _other_holder(others: List[tangled_session.Login], ssh: str) -> dict:
    is_known = True
    for login in others:
        is_on = tangled_login.is_on_account(login.handle, ssh)
        if is_on:
            return {"state": "another", "account": _shown(login)}
        is_known = is_known and is_on is False
    return {"state": "nobody" if is_known else "unknown"}


def _push_is_refused(folder: str, path: str) -> bool:
    try:
        git_access.check_push(folder, "git@tangled.org:" + path)
    except git_access.Failure as failure:
        return failure.cause in (git_access.REFUSED, git_access.MISSING)
    return False


def invite(args) -> dict:
    client, repository = tangled.reached(args.repository)
    client.let_in(repository.held, args.did)
    return {}


def pipeline(args) -> Optional[dict]:
    """The newest run that the push of this commit started, or None when there is none yet. It is `unknown` for a private
    repository that its CI was never told of, with the page where its owner does that."""
    client, repository = tangled.reached(args.repository)
    try:
        runs = client.pipelines(repository.held, [args.commit], tangled.PUSH_EVENT, 1)
    except NoAccess:
        if not repository.held.is_private:
            raise
        return {"link": tangled.ci_settings(repository.path), "state": "unknown", "failed_step": None}
    if not runs:
        return None
    page, workflows = "%s/pipelines/%s" % (repository.url, runs[0]["id"]), runs[0]["workflows"]
    chosen = next((each for each in workflows if each["status"] in RUNNING),
                  next((each for each in workflows if each["status"] != "success"), None))
    if not chosen:
        return {"link": page, "state": "passed", "failed_step": None}
    link, is_running = "%s/workflow/%s" % (page, chosen["id"]), chosen["status"] in RUNNING
    return {"link": link, "state": "running" if is_running else "failed",
            "failed_step": None if is_running else _failed_step(client.log(repository.held, runs[0]["id"], chosen["name"]))}


def _failed_step(frames: List[dict]) -> Optional[str]:
    return next((frame["content"] for frame in frames if frame.get("outcome") not in (None, "success")), None)


def cmd_on_tangled(args) -> None:
    cli.person_only("on-tangled")
    if identity.is_suede():
        cli.fail("`suede on-tangled` acts as the person, and Suede acts here. Nothing was changed.")
    try:
        print(json.dumps(args.does(args)))
    except Failure as failure:
        cli.fail(str(failure))


def register(add) -> None:
    steps = add("on-tangled", cmd_on_tangled, "a step of `suede new` and `suede move`: ask or change Tangled").add_subparsers(
        dest="what", required=True)
    for name, does in (("logins", logins), ("login", login_of), ("look-up", look_up), ("create", create),
                       ("invite", invite), ("pipeline", pipeline), ("key-holder", key_holder),
                       ("key-taken-as", key_taken_as), ("let-in", let_in)):
        step = steps.add_parser(name)
        step.set_defaults(does=does)
        if does in (login_of, key_holder):
            step.add_argument("owner", help="Its handle or DID")
        elif does is not logins:
            step.add_argument("repository", help="<owner>/<name>, or its DID")
        if does is create:
            step.add_argument("--visibility", choices=("private", "public"), required=True)
        if does in (invite, let_in):
            step.add_argument("did")
        if does in (key_holder, key_taken_as, let_in):
            step.add_argument("--from", dest="checkout", metavar="CHECKOUT")
        if does is pipeline:
            step.add_argument("commit")
