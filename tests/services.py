"""Tangled's services for the tests: `tests/stand-ins/tangled-services`, run in this process, and someone at a browser."""
import importlib.machinery
import importlib.util
import json
import os
import re
import signal
import threading
import urllib.error
import urllib.request
from unittest import mock

from suede import tangled_client, tangled_session
from tests.tangled import STAND_IN

SERVICES = STAND_IN + "-services"


def load_services():
    loader = importlib.machinery.SourceFileLoader("stand_in_services", SERVICES)
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(module)
    return module


services = load_services()


def send(verb, url, headers, body=None):
    """What `tangled_client.send` does, without a process."""
    found = services.answer(os.environ["STAND_IN_TANGLED"], verb, url, headers, (body or b"").decode())
    if found is None:
        raise tangled_client.unreached(url.split("/")[2])
    return tangled_client.Response(found[0], {name.lower(): text for name, text in found[1].items()}, found[2].encode())


def without_signatures():
    """For tests that are not about the proofs: making one and checking it start a process each."""
    return (mock.patch.object(tangled_session, "_signature", lambda _key, _text: ""),
            mock.patch.object(services.Services, "proved", lambda *_args: "a key"))


class Browser:
    """Shows the sign-in page, and whoever sits there does `does`: `approve`, `deny`, approve as the account with that
    handle, `close` the tab, or `cancel` with Ctrl-C in the terminal."""

    def __init__(self, folder):
        self.folder = folder
        self.does = "approve"
        self.opened = []  # the addresses that it was given
        self.shows = ""  # the page that it ended on
        self.visits = []

    def open(self, address):
        self.opened.append(address)
        page = services.Services(self.folder).page(address)
        if self.does == "close":
            return
        if self.does == "cancel":
            threading.Timer(0.02, os.kill, (os.getpid(), signal.SIGINT)).start()
            return
        with open(page) as handle:
            links = dict(re.findall(r'<a id="([^"]+)" href="([^"]+)"', handle.read()))
        self.visit(services.html.unescape(links[self.does]))

    def visit(self, address):
        thread = threading.Thread(target=self._get, args=(address,), daemon=True)
        thread.start()
        self.visits.append(thread)

    def _get(self, address):
        try:
            with urllib.request.urlopen(address, timeout=5) as answer:
                self.shows = answer.read().decode()
        except urllib.error.HTTPError as refused:
            with refused:
                self.shows = refused.read().decode()

    def page(self):
        """What it shows once the sign-in is over."""
        for thread in self.visits:
            thread.join(5)
        return self.shows


def sign_in(folder, handle):
    """The person or Suede, whoever acts, is signed in as `handle`."""
    browser = Browser(folder)
    return tangled_session.sign_in(handle, browser.open, tangled_session.store)


def oauth(folder):
    with open(os.path.join(folder, "oauth.json")) as handle:
        return json.load(handle)


def requests(folder):
    """Every request, as `<DID of who made it> <verb> <host> <method or path>`, with the status of a refusal."""
    try:
        with open(os.path.join(folder, "requests")) as handle:
            return handle.read().splitlines()
    except FileNotFoundError:
        return []
