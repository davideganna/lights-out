"""The Tracker protocol and make_tracker (no network)."""

from __future__ import annotations

import inspect
import re
from pathlib import Path

import httpx
import pytest

from lights_out.core.config import Config, ConfigError
from lights_out.core.tracker import Tracker, make_tracker
from lights_out.integrations.trello import TrelloClient

SRC = Path(__file__).resolve().parent.parent / "src" / "lights_out"


def _members() -> set[str]:
    return {n for n, v in vars(Tracker).items() if not n.startswith("_") and callable(v)}


def _client() -> TrelloClient:
    http = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(500)))
    return TrelloClient("k", "t", "b", http=http)


def test_trello_client_satisfies_tracker():
    assert isinstance(_client(), Tracker)


def test_every_tracker_call_in_src_is_declared_on_the_protocol():
    called: set[str] = set()
    for path in SRC.rglob("*.py"):
        called |= set(re.findall(r"\btracker\.(\w+)\(", path.read_text()))
    assert called
    assert called <= _members(), called - _members()


def test_tracker_errors_share_a_base():
    from lights_out.core.tracker import TrackerError
    from lights_out.integrations.jira import JiraError
    from lights_out.integrations.trello import TrelloError

    assert issubclass(TrelloError, TrackerError) and issubclass(JiraError, TrackerError)


def test_protocol_members_match_trello_client_signatures():
    for name in _members():
        impl = getattr(TrelloClient, name)
        assert list(inspect.signature(impl).parameters) == list(inspect.signature(getattr(Tracker, name)).parameters)


def _cfg(**kw) -> Config:
    return Config(trello_api_key="k", trello_token="t", trello_board_id="b", github_token="g", **kw)


def test_make_tracker_default_is_trello():
    assert isinstance(make_tracker(_cfg()), TrelloClient)


def test_make_tracker_unknown_value():
    with pytest.raises(ConfigError, match="asana"):
        make_tracker(_cfg(tracker="asana"))
