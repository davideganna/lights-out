"""Jira Cloud adapter: no network (httpx.MockTransport with recorded-style fixtures)."""

from __future__ import annotations

import base64
import inspect

import httpx
import pytest
from jira_fake import BASE, FakeJira, fixture

from lights_out.core.config import Config
from lights_out.core.models import Ticket
from lights_out.core.tracker import Tracker, TrackerError, make_tracker
from lights_out.integrations.jira import COMMENT_LIMIT, JiraClient, JiraError, adf_to_text, status_changer, text_to_adf


def doc(*nodes):
    return {"type": "doc", "version": 1, "content": list(nodes)}


def para(*content):
    return {"type": "paragraph", "content": list(content)}


def text(t, **marks):
    node = {"type": "text", "text": t}
    if "href" in marks:
        node["marks"] = [{"type": "link", "attrs": {"href": marks["href"]}}]
    return node


def item(*content):
    return {"type": "listItem", "content": list(content)}


# --- search ------------------------------------------------------------------------------------
def test_cards_in_pages_through_next_page_token_and_keeps_order():
    pages = iter([fixture("search_page1"), fixture("search_page2")])
    fake = FakeJira({("POST", "/search/jql"): lambda r: next(pages)})
    tickets = fake.client(jql="issuetype = Task").cards_in('Queued "now"')
    assert [t.id for t in tickets] == ["LO-3", "LO-1", "LO-2"]
    first, second = (b for _p, b in fake.calls("POST"))
    assert first["jql"] == ('project = "LO" AND status = "Queued \\"now\\"" AND (issuetype = Task) ORDER BY Rank ASC')
    assert "nextPageToken" not in first and second["nextPageToken"] == "tok2"
    assert second["jql"] == first["jql"] and first["fields"] == ["summary", "labels", "status"]
    assert tickets[0].title == "Third" and tickets[0].labels == ["app"] and tickets[0].description == ""
    assert tickets[0].short_id == "LO-3" and tickets[0].comments == []


def test_cards_in_without_extra_jql():
    fake = FakeJira({("POST", "/search/jql"): {"issues": []}})
    assert fake.client().cards_in("Queued") == []
    assert fake.calls("POST")[0][1]["jql"] == 'project = "LO" AND status = "Queued" ORDER BY Rank ASC'


# --- get_ticket --------------------------------------------------------------------------------
def test_get_ticket_fields_and_comment_identities():
    fake = FakeJira({("GET", "/issue/LO-12"): fixture("issue"), ("GET", "/myself"): {"accountId": "acc-bot"}})
    t = fake.client().get_ticket("LO-12")
    assert (t.id, t.short_id, t.title, t.labels) == ("LO-12", "LO-12", "Add filter", ["app"])
    assert t.url == f"{BASE}/browse/LO-12" and t.checklists == []
    assert t.description == "## Goal\n\nAdd a filter to the list.\n\n- by name\n- by date"
    assert [(c.author, c.text, c.date, c.username) for c in t.comments] == [
        ("Alice", "First", "2026-11-01 09:00", "alice@example.com"),
        ("Bob", "Second", "2026-11-02 10:05", "acc-bob"),
    ]


def test_get_ticket_pages_through_comments_when_truncated():
    issue = fixture("issue")
    issue["fields"]["comment"] = {"total": 3, "comments": issue["fields"]["comment"]["comments"][:1]}
    all_comments = fixture("issue")["fields"]["comment"]["comments"] + [
        {
            "author": {"accountId": "acc-c", "displayName": "Cy"},
            "created": "2026-11-03T00:00:00.000+0000",
            "body": doc(para(text("Third"))),
        }
    ]
    fake = FakeJira(
        {
            ("GET", "/issue/LO-12"): issue,
            ("GET", "/myself"): {"accountId": "acc-bot"},
            ("GET", "/issue/LO-12/comment"): {"total": 3, "comments": all_comments},
        }
    )
    assert [c.text for c in fake.client().get_ticket("LO-12").comments] == ["First", "Second", "Third"]


def test_own_comments_use_the_account_id_even_when_an_email_is_shown():
    issue = fixture("issue")
    fake = FakeJira({("GET", "/issue/LO-12"): issue, ("GET", "/myself"): {"accountId": "ACC-alice"}})
    client = fake.client()
    assert client.me() == "acc-alice"
    assert client.get_ticket("LO-12").comments[0].username == "acc-alice"


def test_own_comments_are_recognised_when_get_ticket_is_called_before_me():
    issue = fixture("issue")
    issue["fields"]["comment"]["comments"].append(
        {
            "author": {"accountId": "ACC-bot", "displayName": "Bot", "emailAddress": "Bot@Example.com"},
            "created": "2026-11-03T00:00:00.000+0000",
            "body": doc(para(text("my plan"))),
        }
    )
    issue["fields"]["comment"]["total"] = 3
    fake = FakeJira({("GET", "/issue/LO-12"): issue, ("GET", "/myself"): {"accountId": "ACC-bot"}})
    t = fake.client().get_ticket("LO-12")  # no me() beforehand
    assert [c.username for c in t.comments] == ["alice@example.com", "acc-bob", "acc-bot"]


# --- ADF -> text ---------------------------------------------------------------------------------
def test_adf_empty():
    assert adf_to_text(None) == "" and adf_to_text({}) == "" and adf_to_text(doc()) == ""


def test_adf_paragraphs_and_headings():
    d = doc({"type": "heading", "attrs": {"level": 3}, "content": [text("Title")]}, para(text("a")), para(text("b")))
    assert adf_to_text(d) == "### Title\n\na\n\nb"


def test_adf_lists():
    bullets = {"type": "bulletList", "content": [item(para(text("x"))), item(para(text("y")))]}
    ordered = {"type": "orderedList", "content": [item(para(text("one"))), item(para(text("two")))]}
    assert adf_to_text(doc(bullets, ordered)) == "- x\n- y\n\n1. one\n2. two"


def test_adf_nested_list():
    inner = {"type": "orderedList", "content": [item(para(text("deep")))]}
    outer = {"type": "bulletList", "content": [item(para(text("top")), inner), item(para(text("next")))]}
    assert adf_to_text(doc(outer)) == "- top\n  1. deep\n- next"


def test_adf_code_block_with_language_and_without():
    code = {"type": "codeBlock", "attrs": {"language": "python"}, "content": [text("print(1)\nprint(2)")]}
    assert adf_to_text(doc(code)) == "```python\nprint(1)\nprint(2)\n```"
    assert adf_to_text(doc({"type": "codeBlock", "content": [text("x")]})) == "```\nx\n```"


def test_adf_link_hardbreak_and_mention():
    p = para(
        text("see "),
        text("docs", href="https://e.x/d"),
        {"type": "hardBreak"},
        {"type": "mention", "attrs": {"text": "@Ann"}},
    )
    assert adf_to_text(doc(p)) == "see [docs](https://e.x/d)\n@Ann"


def test_adf_unknown_nodes_become_their_text():
    weird = {"type": "mediaGroup", "content": [{"type": "fancy", "content": [text("kept")]}, text(" text")]}
    assert adf_to_text(doc(weird)) == "kept text"
    assert adf_to_text(doc({"type": "panel", "content": [para(text("note"))]})) == "note"


# --- text -> ADF ---------------------------------------------------------------------------------
def test_text_to_adf_paragraphs_and_hard_breaks():
    assert text_to_adf("one\ntwo\n\nthree") == {
        "type": "doc",
        "version": 1,
        "content": [
            para(text("one"), {"type": "hardBreak"}, text("two")),
            para(text("three")),
        ],
    }


def test_text_to_adf_code_fence_with_language():
    out = text_to_adf("before\n```py\nx = 1\n\ny = 2\n```\nafter")["content"]
    assert [n["type"] for n in out] == ["paragraph", "codeBlock", "paragraph"]
    assert out[1] == {"type": "codeBlock", "attrs": {"language": "py"}, "content": [text("x = 1\n\ny = 2")]}


def test_text_to_adf_bullets_and_mixed():
    out = text_to_adf("Intro\n- a\n* b\nOutro")["content"]
    assert [n["type"] for n in out] == ["paragraph", "bulletList", "paragraph"]
    assert [i["content"][0]["content"][0]["text"] for i in out[1]["content"]] == ["a", "b"]


def _no_empty_text(node):
    if node.get("type") == "text":
        assert node["text"]
    for c in node.get("content", []):
        _no_empty_text(c)


def test_text_to_adf_never_emits_empty_text_nodes():
    for src in ["", "\n\n", "a\n\n\n\nb\n", "```\n```", "- \n- x", "```py\n```\nz", "line\n\nunclosed\n```x\ncode"]:
        _no_empty_text(text_to_adf(src))


def test_text_round_trip():
    src = "Hello\n\n- one\n- two\n\n```sh\nls -l\n```\n\nBye"
    assert adf_to_text(text_to_adf(src)) == src


def test_comment_is_posted_as_adf_and_cut_at_the_limit():
    fake = FakeJira({("POST", "/issue/LO-12/comment"): {}})
    fake.client().comment("LO-12", "x" * (COMMENT_LIMIT + 500))
    body = fake.calls("POST")[0][1]["body"]
    assert body["type"] == "doc" and body["version"] == 1
    assert len(body["content"][0]["content"][0]["text"]) == COMMENT_LIMIT


# --- move ----------------------------------------------------------------------------------------
def test_move_posts_the_matching_transition_case_insensitively():
    fake = FakeJira(
        {
            ("GET", "/issue/LO-12"): {"fields": {"status": {"name": "Queued"}}},
            ("GET", "/issue/LO-12/transitions"): fixture("transitions"),
            ("POST", "/issue/LO-12/transitions"): {},
        }
    )
    fake.client().move("LO-12", "in progress", top=False)
    assert fake.calls("POST") == [("/issue/LO-12/transitions", {"transition": {"id": "11"}})]


def test_move_is_a_no_op_when_already_in_the_status():
    fake = FakeJira({("GET", "/issue/LO-12"): {"fields": {"status": {"name": "Done"}}}})
    fake.client().move("LO-12", "Done")
    assert fake.calls("POST") == []


def test_move_without_a_transition_names_current_and_reachable_statuses():
    fake = FakeJira(
        {
            ("GET", "/issue/LO-12"): {"fields": {"status": {"name": "Queued"}}},
            ("GET", "/issue/LO-12/transitions"): fixture("transitions"),
        }
    )
    with pytest.raises(JiraError) as e:
        fake.client().move("LO-12", "Reviewing")
    msg = str(e.value)
    assert "LO-12" in msg and "'Queued'" in msg and "'Reviewing'" in msg
    assert "Done" in msg and "In Progress" in msg and "Needs Info" in msg
    assert fake.calls("POST") == []


# --- queued_by -----------------------------------------------------------------------------------
def histories():
    return fixture("changelog_page1")["values"] + fixture("changelog_page2")["values"]


def test_status_changer_most_recent_wins_and_ignore_is_skipped():
    assert status_changer(histories(), "Queued", None) == "acc-bot"
    assert status_changer(histories(), "Queued", "ACC-BOT") == "alice@example.com"


def test_status_changer_ignores_by_email_and_falls_back_to_account_id():
    assert status_changer(histories(), "Queued", "Alice@Example.com") == "acc-bot"
    hs = [
        {
            "created": "2026-01-01T00:00:00.000+0000",
            "author": {"accountId": "Acc-X"},
            "items": [{"field": "status", "toString": "Queued"}],
        }
    ]
    assert status_changer(hs, "Queued") == "acc-x"


def test_status_changer_no_match():
    assert status_changer(histories(), "Done") is None
    assert status_changer([], "Queued") is None
    assert status_changer(histories(), "Queued", "acc-bot") == "alice@example.com"
    only_bot = [h for h in histories() if h["author"]["accountId"] == "acc-bot"]
    assert status_changer(only_bot, "Queued", "acc-bot") is None


def test_queued_by_pages_through_the_changelog():
    starts = []

    def changelog(request):
        start = int(request.url.params["startAt"])
        starts.append(start)
        return fixture("changelog_page1" if start == 0 else "changelog_page2")

    fake = FakeJira({("GET", "/issue/LO-12/changelog"): changelog})
    assert fake.client().queued_by("LO-12", "Queued", "acc-bot") == "alice@example.com"
    assert starts == [0, 2]


# --- me, statuses, labels --------------------------------------------------------------------------
def test_me_returns_the_account_id_once():
    fake = FakeJira({("GET", "/myself"): {"accountId": "acc-bot", "emailAddress": "bot@example.com"}})
    client = fake.client()
    assert client.me() == "acc-bot" and client.me() == "acc-bot"
    assert len(fake.requests) == 1


def test_list_ids_collects_statuses_across_issue_types():
    fake = FakeJira({("GET", "/project/LO/statuses"): fixture("project_statuses")})
    assert fake.client().list_ids() == {"Queued": "1", "In Progress": "2", "Done": "3", "Needs Info": "4"}


def test_ensure_lists_reports_missing_statuses_and_creates_nothing():
    fake = FakeJira({("GET", "/project/LO/statuses"): fixture("project_statuses")})
    client = fake.client()
    with pytest.raises(JiraError, match=r"Triaged.*Workflows") as e:
        client.ensure_lists(["Queued", "Triaged", "Done"])
    assert "Queued'" not in str(e.value).split("(found")[0]
    assert client.ensure_lists(["Queued", "Done"]) == []
    assert all(m == "GET" for m, _p, _b in fake.requests)


def test_ensure_labels_is_a_no_op():
    fake = FakeJira()
    assert fake.client().ensure_labels(["a", "b"]) == []
    assert fake.requests == []


# --- auth and errors -----------------------------------------------------------------------------
def test_basic_auth_header_is_sent_and_token_not_in_errors():
    seen = {}

    def handler(request):
        seen["auth"] = request.headers["Authorization"]
        return httpx.Response(401, text="unauthorized")

    client = JiraClient(BASE, "bot@example.com", "s3cret-token", "LO", http=None)
    client._http = httpx.Client(
        transport=httpx.MockTransport(handler), base_url=f"{BASE}/rest/api/3", auth=("bot@example.com", "s3cret-token")
    )
    with pytest.raises(JiraError) as e:
        client.me()
    assert seen["auth"] == "Basic " + base64.b64encode(b"bot@example.com:s3cret-token").decode()
    assert "401" in str(e.value) and "s3cret-token" not in str(e.value)
    assert isinstance(e.value, TrackerError)


def test_default_client_targets_the_v3_api_with_basic_auth():
    client = JiraClient(BASE + "/", "bot@example.com", "tok", "LO")
    assert str(client._http.base_url).rstrip("/") == f"{BASE}/rest/api/3"
    assert client._http.auth is not None


# --- protocol, factory, branches -------------------------------------------------------------------
def test_jira_client_satisfies_tracker_with_matching_signatures():
    client = FakeJira().client()
    assert isinstance(client, Tracker)
    for name, member in vars(Tracker).items():
        if name.startswith("_") or not callable(member):
            continue
        assert list(inspect.signature(getattr(JiraClient, name)).parameters) == list(
            inspect.signature(member).parameters
        )


def test_make_tracker_builds_a_jira_client():
    cfg = Config(
        trello_api_key="",
        trello_token="",
        trello_board_id="",
        github_token="g",
        tracker="jira",
        jira_base_url=BASE,
        jira_email="bot@example.com",
        jira_api_token="tok-secret",
        jira_project_key="LO",
        jira_jql="issuetype = Task",
    )
    client = make_tracker(cfg)
    assert isinstance(client, JiraClient) and client.project_key == "LO" and client.jql == "issuetype = Task"
    assert "tok-secret" not in repr(cfg)


def test_branch_names_for_jira_keys_and_trello_ids(tmp_path):
    import re
    import subprocess

    jira = Ticket(id="LO-12", short_id="LO-12", title="Add a Filter!", description="", url="")
    assert jira.branch == "agent/lo-12-add-a-filter"
    assert re.fullmatch(r"agent/[a-z0-9][a-z0-9-]*", jira.branch)
    subprocess.run(["git", "check-ref-format", "--branch", jira.branch], check=True, capture_output=True)
    assert (
        Ticket(id="abc", short_id="12", title="Add a Filter!", description="", url="").branch == "agent/12-add-a-filter"
    )
