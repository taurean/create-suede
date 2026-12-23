"""The client for Tangled's services and the session it uses, against the stand-in for them in this process."""
import contextlib
import http.server
import json
import multiprocessing
import os
import tempfile
import threading
import unittest
import urllib.error
from unittest import mock

from suede import identity, lib, tangled_client, tangled_session
from suede.host_types import Failure, NoAccess, NotFound, Offline, SignedOut, Unfinished, Unreadable
from tests import services
from tests.tangled import ADA, AS_SUEDE, BOB, STAND_IN, STUDIO, SUEDE, on_services, send, stand_in

TICKET = tangled_client.TICKET
ATTESTATION = tangled_client.ATTESTATION
KNOT, OLD_KNOT = stand_in.KNOT, stand_in.OLD_KNOT
AT_ONCE = multiprocessing.get_context("fork")


def in_a_process(did, start, answers):
    start.wait()
    try:
        answers.put(tangled_session.Session(did).ask("GET", "com.atproto.server.getServiceAuth", {
            "aud": "did:web:knot.example", "lxm": "org.tangled.repo.createRepo", "exp": 1})["token"] and "signed")
    except Failure as failure:
        answers.put(str(failure))


class OnServices(unittest.TestCase):
    """`ada.example` is signed in as the person. Suede has an account on its record, and no login."""
    signs = True  # whether its requests have real proofs

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = os.path.join(os.path.realpath(temp.name), "tangled")
        self.state = os.path.join(os.path.realpath(temp.name), "state")
        env = {name: "" for name in ("CLAUDE_CODE_SESSION_ID", "CLAUDECODE", identity.SWITCH)}
        for patcher in (mock.patch.dict(os.environ, dict(env, STAND_IN_TANGLED=self.folder)),
                        mock.patch.object(lib, "STATE_DIR", self.state),
                        *on_services(self.signs)):
            patcher.start()
            self.addCleanup(patcher.stop)
        os.makedirs(self.state)
        lib.replace_file(os.path.join(self.state, identity.RECORD), lib.json_text(
            {"handle": "suede.example", "did": SUEDE, "key": "a-key"}))
        services.sign_in(self.folder, "ada.example")

    @contextlib.contextmanager
    def as_suede(self):
        with mock.patch.dict(os.environ, AS_SUEDE):
            yield

    def client(self):
        return tangled_client.Client(tangled_session.acting())

    def client_of(self, handle):
        """Someone else than the person at this Mac."""
        with mock.patch.object(lib, "STATE_DIR", os.path.join(self.folder, "home-of-" + handle)):
            did = services.sign_in(self.folder, handle).did
            held = tangled_session.Session(did).held()
        session = tangled_session.Session(did)
        session.held = lambda: held
        return tangled_client.Client(session)

    def file(self, name, content=None):
        path = os.path.join(self.folder, name)
        if content is not None:
            stand_in.save(path, content)
        return stand_in.load(path, {})

    def repository(self, name="diary", **facts):
        """A private repository of Ada's, or with `visibility="public"` one that everyone sees."""
        made = self.client().create(KNOT, name, is_private=True)
        path = "repositories/ada.example.%s.json" % name
        self.file(path, dict(self.file(path), **facts))
        return self.client().repository_at(made.did)

    def records(self, name="diary"):
        return self.file("repositories/ada.example.%s.json" % name)["records"]


class SessionTest(OnServices):
    def ends_now(self, on_this_mac):
        """The access token ends, and this Mac knows it by the clock, or only once the server says so."""
        stand_in.change_sessions(self.folder, "ada.example", ends=0)
        path = os.path.join(self.state, "tangled-logins", "person", ADA + ".json")
        held = stand_in.load(path)
        if on_this_mac:
            held["tokens"]["ends"] = 0
        stand_in.save(path, held)

    def test_eight_processes_that_find_the_token_ended_all_succeed_with_one_refresh(self):
        for turn, on_this_mac in enumerate((True, False), 1):
            self.ends_now(on_this_mac)
            start, answers = AT_ONCE.Barrier(8), AT_ONCE.Queue()
            running = [AT_ONCE.Process(target=in_a_process, args=(ADA, start, answers)) for _ in range(8)]
            for each in running:
                each.start()
            self.assertEqual([answers.get(timeout=20) for _ in running], ["signed"] * 8)
            for each in running:
                each.join()
            self.assertEqual(services.oauth(self.folder)["refreshes"], turn)

    def test_a_refresh_token_that_the_server_saw_before_ends_the_login(self):
        path = os.path.join(self.state, "tangled-logins", "person", ADA + ".json")
        before = stand_in.load(path)
        self.ends_now(True)
        self.client().repository_at(self.repository().did)
        stand_in.save(path, dict(before, tokens=dict(before["tokens"], ends=0)))
        for _ in range(2):
            asked = len(services.requests(self.folder))
            with self.assertRaises(SignedOut) as stopped:
                self.client().repository(ADA, "diary")
            self.assertEqual(str(stopped.exception), "the login of @ada.example on Tangled has ended. Run `suede login "
                                                     "ada.example`")
        self.assertEqual(len(services.requests(self.folder)), asked, "a login that has ended is not tried again")
        self.assertNotIn("tokens", stand_in.load(path))

    def test_nobody_signed_in(self):
        with self.as_suede():
            for ask in (lambda: self.client().repository(ADA, "pantry"), lambda: self.client().create(KNOT, "x", is_private=True)):
                with self.assertRaises(SignedOut) as stopped:
                    ask()
                self.assertEqual(str(stopped.exception), "Suede is not signed in to Tangled. The person runs `suede setup "
                                                         "--tangled suede.example` in their own terminal")

    def test_a_login_of_the_tangled_program_is_not_used_and_the_first_command_says_what_to_run(self):
        with self.as_suede():
            os.makedirs(identity.login_folder())
            stand_in.save(os.path.join(identity.login_folder(), "accounts.json"), [{"did": SUEDE, "status": "valid"}])
            with self.assertRaisesRegex(SignedOut, "`suede setup --tangled suede.example`"):
                self.client()

    def test_neither_the_person_nor_suede_acts_with_the_login_of_the_other(self):
        with self.as_suede():
            services.sign_in(self.folder, "suede.example")
            self.assertEqual(self.client().session.did, SUEDE)
            tangled_session.forget(SUEDE)
            self.assertRaises(SignedOut, self.client)
            services.sign_in(self.folder, "suede.example")
        tangled_session.forget(ADA)
        with self.assertRaisesRegex(SignedOut, "you are not signed in to Tangled. Run `suede login <handle>`"):
            self.client()

    def test_a_login_that_ended_does_not_make_another_account_act(self):
        services.sign_in(self.folder, "studio.example")
        self.assertEqual(self.client().session.did, STUDIO)
        stand_in.change_sessions(self.folder, "studio.example", ends=0, ended=True)
        for _ in range(2):
            with self.assertRaisesRegex(SignedOut, "@studio.example"):
                self.client().repository(ADA, "pantry")

    def test_a_login_outlives_a_refresh_without_a_network(self):
        self.ends_now(True)
        open(os.path.join(self.folder, "offline"), "w").close()
        with self.assertRaisesRegex(Offline, "Tangled could not be reached: pds.example did not answer"):
            self.client().repository(ADA, "pantry")
        os.remove(os.path.join(self.folder, "offline"))
        self.assertTrue(self.repository().is_private)

    def test_the_end_of_a_login_reaches_the_server(self):
        self.client().session.end()
        self.assertTrue(services.oauth(self.folder)["sessions"][0]["ended"])
        self.assertEqual(tangled_session.logins(), [])


class WhereTest(OnServices):
    def test_a_handle_a_did_and_a_repository_lead_to_the_hosts_that_hold_them(self):
        ada = tangled_client.Account(ADA, "ada.example", "https://pds.example")
        self.assertEqual((tangled_client.account("ada.example"), tangled_client.account(ADA)), (ada, ada))
        found = self.repository(spindle="did:web:spindle.example", leased=True)
        self.assertEqual(found, tangled_client.Repository(
            "did:plc:ada-diary", ADA, "diary", KNOT, "spindle.example", "private"))
        self.assertEqual(self.client().repository(ADA, "Diary"), found)

    def test_a_knot_or_a_spindle_is_found_in_each_form_that_names_it(self):
        for service, host in (("https://knot.example/repo/3lzqk22222223", KNOT),
                              ("https://knot.example:5555/repo/did:plc:ada-diary/", "knot.example:5555"),
                              ("https://knot.example", KNOT), ("https://knot.example:5555/", "knot.example:5555"),
                              ("did:web:knot.example", KNOT), ("did:web:knot.example%3A5555", "knot.example:5555"),
                              ("knot.example", KNOT)):
            self.assertEqual(tangled_client.host_of(service), host, service)
        for service in ("http://knot.example", "http://knot.example/repo/diary", "https:///repo/diary",
                        "https://ada@knot.example/repo/diary", "https://knot.example/repo/",
                        "https://knot.example/repo/diary/more", "https://knot.example/other/diary",
                        "did:web:knot.example/repo/diary"):
            with self.assertRaises(Unreadable, msg=service) as stopped:
                tangled_client.host_of(service)
            self.assertEqual(str(stopped.exception),
                             "Tangled names a service that Suede cannot address: " + service)

    def test_a_private_repository_with_an_endpoint_of_its_own_is_read_on_its_knot(self):
        self.assertEqual(self.repository(own_endpoint=True), tangled_client.Repository(
            "did:plc:ada-diary", ADA, "diary", KNOT, None, "private"))

    def test_a_handle_that_nobody_has_and_one_that_its_account_does_not_claim(self):
        with self.assertRaisesRegex(NotFound, "there is no account @nobody.example"):
            tangled_client.account("nobody.example")
        with mock.patch.object(stand_in.Services, "did", lambda *_: BOB), \
                self.assertRaisesRegex(NotFound, "@ada.example leads to, did:plc:bob, does not go by that name"):
            tangled_client.account("ada.example")

    def test_what_names_a_did_in_a_form_that_could_lead_elsewhere_is_not_asked_for(self):
        for did in ("did:plc:../x", "did:web:evil.example/x", "did:key:z6Mk"):
            asked = len(services.requests(self.folder))
            self.assertRaises(Unreadable, tangled_client.document, did)
            self.assertEqual(len(services.requests(self.folder)), asked)


class RecordTest(OnServices):
    signs = False
    TICKET = {"$type": TICKET, "state": "open", "title": {"text": "The list loses its order"}}

    def test_a_private_repository_is_for_its_owner_and_whoever_was_let_in(self):
        diary = self.repository(leased=True, collaborators=[SUEDE])
        self.assertEqual(self.client_of("suede.example").repository(ADA, "diary"), diary)
        bob = self.client_of("bob.example")
        with self.assertRaisesRegex(NoAccess, "is private or does not exist"):
            bob.repository_at(diary.did)
        self.assertRaises(NotFound, bob.repository, ADA, "diary")
        with self.assertRaisesRegex(NoAccess, "is private or does not exist"):
            tangled_client.xrpc("GET", KNOT, "com.atproto.repo.getRecord", {
                "repo": diary.did, "collection": tangled_client.MANIFEST, "rkey": "self"})

    def test_a_record_and_its_change_are_attested_where_whoever_sees_the_repository_can_see_it(self):
        for visibility, attested, elsewhere in (("public", "public.json", "pocket.json"),
                                                ("private", "pocket.json", "public.json")):
            name = "a-%s-list" % visibility
            client, repository = self.client(), self.repository(name, visibility=visibility)
            written = client.add(repository, TICKET, self.TICKET)
            client.change(repository, written.uri, lambda value: dict(value, state="closed"))
            held = self.records(name)[TICKET + "/1"]
            self.assertEqual(held["value"], dict(self.TICKET, state="closed", **{"x-tngl-editor": ADA}))

            def attestations(file):
                return [value for key, value in self.file(file).get(ADA, {}).items()
                        if key.startswith(ATTESTATION) and value["subject"]["uri"] == written.uri]

            made = attestations(attested)
            self.assertEqual([each["subject"]["cid"] for each in made], [written.cid, held["cid"]])
            self.assertTrue(all(each["change"] for each in made))
            self.assertEqual(attestations(elsewhere), [])

    def test_a_write_whose_attestation_fails_says_that_it_is_saved(self):
        client, repository = self.client(), self.repository()
        real = send

        def without_the_pocket(verb, url, headers, body=None):
            if "pocket.putRecord" in url and ATTESTATION.encode() in (body or b""):
                raise tangled_client.unreached("api.tangled.org")
            return real(verb, url, headers, body)

        with mock.patch.object(tangled_client, "send", without_the_pocket), \
                self.assertRaisesRegex(Unfinished, "is saved on Tangled, but not yet shown as from your account"):
            client.add(repository, TICKET, self.TICKET)
        self.assertEqual(list(self.records()), [TICKET + "/1"])

    def test_a_write_that_is_refused_or_that_someone_was_faster_than_writes_nothing(self):
        repository = self.repository(visibility="public")
        written = self.client().add(repository, TICKET, self.TICKET)
        before, attested = self.records(), len(self.file("public.json")[ADA])
        bob = self.client_of("bob.example")
        with self.assertRaisesRegex(NoAccess, "knot.example refuses that to your account on Tangled: only the owner"):
            bob.change(repository, written.uri, lambda value: dict(value, state="closed"))
        self.assertEqual(self.records(), before)

        def slowly(value):
            self.client().change(repository, written.uri, lambda other: dict(other, state="completed"))
            return dict(value, state="closed")

        with self.assertRaisesRegex(Failure, "someone changed it on Tangled at the same moment, so nothing was written"):
            self.client().change(repository, written.uri, slowly)
        self.assertEqual(self.records()[TICKET + "/1"]["value"]["state"], "completed")
        self.assertEqual((len(self.file("public.json")[ADA]), BOB in self.file("public.json")), (attested + 1, False))

    def test_without_a_network_nothing_counts_as_missing_or_signed_out(self):
        client, repository = self.client(), self.repository()
        open(os.path.join(self.folder, "offline"), "w").close()
        for ask in (lambda: client.repository(ADA, "diary"), lambda: client.repository_at(repository.did),
                    lambda: client.add(repository, TICKET, self.TICKET), lambda: tangled_client.account("ada.example")):
            self.assertRaises(Offline, ask)


class PrivateRepositoryTest(OnServices):
    signs = False

    def test_it_is_made_where_only_the_owner_sees_it_and_deleted_whole(self):
        client, made = self.client(), self.repository()
        self.assertEqual(self.file("pocket.json")[ADA][tangled_client.DECLARATION + "/diary"]["repo"], made.did)
        self.assertNotIn(ADA, self.file("public.json"))
        self.assertRaises(NotFound, client.repository, ADA, "diary")
        client.refresh_lease(made)
        self.assertEqual(client.repository(ADA, "diary"), made)
        client.delete(made)
        self.assertEqual((self.file("pocket.json")[ADA], os.listdir(os.path.join(self.folder, "repositories"))), ({}, []))

    def test_a_knot_that_cannot_keep_it_private_and_a_name_that_is_taken_make_nothing(self):
        with self.assertRaisesRegex(Failure, "knot.old.example cannot hold private repositories. Nothing was made"):
            self.client().create(OLD_KNOT, "diary", is_private=True)
        self.assertFalse(os.path.exists(os.path.join(self.folder, "repositories")))
        self.repository()
        with self.assertRaisesRegex(Failure, "you already have a private repository Diary on Tangled"):
            self.client().create(KNOT, "Diary", is_private=True)
        self.assertEqual(os.listdir(os.path.join(self.folder, "repositories")), ["ada.example.diary.json"])

    def test_one_that_cannot_be_listed_is_not_left_behind(self):
        real = send

        def with_a_full_pocket(verb, url, headers, body=None):
            if "pocket.putRecord" in url:
                return tangled_client.Response(500, {}, b"no space left")
            return real(verb, url, headers, body)

        with mock.patch.object(tangled_client, "send", with_a_full_pocket), \
                self.assertRaisesRegex(Failure, "refused with 500: no space left"):
            self.client().create(KNOT, "diary", is_private=True)
        self.assertEqual(os.listdir(os.path.join(self.folder, "repositories")), [])


class AnswerTest(unittest.TestCase):
    """What the services say when they refuse, in the forms that they had in December 2026."""

    def setUp(self):
        for patcher in (mock.patch.dict(os.environ, {identity.SWITCH: ""}), mock.patch.object(lib, "ROOT", "/scratch")):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_each_refusal_is_the_failure_that_the_commands_know(self):
        for status, body, kind, said in (
                (400, '{"error":"RepoNotFound","message":"couldn\'t find repo: did:plc:x"}', NoAccess, "private or does"),
                (400, '{"error":"RecordNotFound","message":"couldn\'t locate record: at://x"}', NotFound, "locate record"),
                (404, '{"error":"RecordNotFound","message":"record not found"}', NotFound, "record not found"),
                (401, '{"error":"AuthenticationRequired","message":"token is expired"}', SignedOut, "`suede login <handle>`"),
                (403, '{"error":"Forbidden","message":"only the owner"}', NoAccess, "only the owner"),
                (409, '{"error":"InvalidSwap","message":"record was at bafy"}', Failure, "nothing was written"),
                (502, '{"error":"UpstreamFailure","message":"knot is down"}', Offline, "knot is down"),
                (503, '{"error":"ProjectionWarming","message":"warming up"}', Offline, "warming up"),
                (504, "<html>gateway timeout</html>", Offline, "answered 504"),
                (403, "error code: 1010", Failure, "refused with 403: error code: 1010"),
                (404, "404 page not found", Failure, "refused with 404: 404 page not found"),
                (429, '["slow down"]', Failure, "refused with 429")):
            failure = tangled_client.failure_of(tangled_client.Response(status, {}, body.encode()), KNOT)
            self.assertEqual((type(failure), said in str(failure)), (kind, True), (status, body, str(failure)))

    def test_an_answer_that_is_not_what_was_asked_for(self):
        for body in (b"<html>", b"[]", b'{"did": '):
            self.assertRaises(Unreadable, tangled_client.fields_of, tangled_client.Response(200, {}, body), KNOT)


class SendTest(unittest.TestCase):
    """The function that the other tests replace."""

    def test_nothing_that_answers_is_offline_and_no_token_goes_out_unencrypted(self):
        for error in (urllib.error.URLError("no route"), TimeoutError("timed out"), http.client.IncompleteRead(b"")):
            with mock.patch.object(tangled_client.OPENER, "open", side_effect=error), \
                    self.assertRaisesRegex(Offline, "could not be reached: knot.example did not answer"):
                tangled_client.send("GET", "https://knot.example/xrpc/x", {})
        with mock.patch.object(tangled_client.OPENER, "open") as opened, self.assertRaises(Unreadable):
            tangled_client.send("GET", "http://knot.example/xrpc/x", {"Authorization": "Bearer x"})
        opened.assert_not_called()

    def test_a_redirect_is_an_answer_and_takes_the_token_nowhere(self):
        asked = []

        class Redirects(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                asked.append(self.path)
                self.send_response(302)
                self.send_header("Location", "/elsewhere")
                self.end_headers()

            def log_message(self, format, *args):
                """Not on the tests' output."""

        with http.server.HTTPServer(("127.0.0.1", 0), Redirects) as server:
            threading.Thread(target=server.handle_request, daemon=True).start()
            with tangled_client.OPENER.open("http://127.0.0.1:%d/" % server.server_address[1], timeout=5) as answer:
                self.assertEqual((answer.status, asked), (302, ["/"]))

    def test_the_stand_in_answers_only_for_a_scratch_disk(self):
        with tempfile.TemporaryDirectory() as folder:
            env = {tangled_client.STAND_IN: STAND_IN, "STAND_IN_TANGLED": folder}
            with mock.patch.dict(os.environ, env):
                with mock.patch.object(lib, "ROOT", folder):
                    said = tangled_client.send("GET", tangled_client.DIRECTORY + "/" + ADA, {})
                    self.assertEqual((said.status, json.loads(said.body)["id"]), (200, ADA))
                    self.assertEqual(said.headers["content-type"], "application/json")
                    open(os.path.join(folder, "offline"), "w").close()
                    self.assertRaises(Offline, tangled_client.send, "GET", tangled_client.DIRECTORY + "/" + ADA, {})
                with mock.patch.object(lib, "ROOT", ""), \
                        mock.patch.object(tangled_client.OPENER, "open", side_effect=OSError) as opened:
                    self.assertRaises(Offline, tangled_client.send, "GET", tangled_client.DIRECTORY + "/" + ADA, {})
                    opened.assert_called_once()


if __name__ == "__main__":
    unittest.main()
