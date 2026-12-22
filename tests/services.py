"""Tangled's sign-in for the tests: someone at a browser, and what the stand-in for them saw."""
import json
import os
import re
import signal
import threading
import urllib.error
import urllib.request

from suede import tangled_session
from tests.tangled import stand_in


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
        page = stand_in.Services(self.folder).page(address)
        if self.does == "close":
            return
        if self.does == "cancel":
            threading.Timer(0.02, os.kill, (os.getpid(), signal.SIGINT)).start()
            return
        with open(page) as handle:
            links = dict(re.findall(r'<a id="([^"]+)" href="([^"]+)"', handle.read()))
        self.visit(stand_in.html.unescape(links[self.does]))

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
