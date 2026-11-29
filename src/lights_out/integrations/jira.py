"""Jira Cloud adapter (REST API v3): read issues, comment on them, move them between statuses.

The stage "columns" are Jira status names (the `LIST_*` settings map stages to them). Repository
routing uses Jira labels. One Jira project per lights-out instance.

Identities: `queued_by`, comment usernames and `ALLOWED_MEMBERS` use the account's lower-cased
email address when Jira returns it (it depends on the user's profile visibility settings),
otherwise the account id. `me()` is the account id; the pipeline's own comments and changes are
recognised by it whichever form the identity takes."""

from __future__ import annotations

from typing import Any

import httpx

from ..core.models import Comment, Ticket
from ..core.tracker import TrackerError

COMMENT_LIMIT = 32000  # Jira's limit is 32767 characters
PAGE = 100


class JiraError(TrackerError):
    pass


# --- Atlassian Document Format ----------------------------------------------------------------


def _inline(node: dict | None) -> str:
    """Text of an inline node (and its children)."""
    if not node:
        return ""
    t = node.get("type")
    if t == "text":
        text = node.get("text", "")
        for mark in node.get("marks") or []:
            if mark.get("type") == "link":
                href = (mark.get("attrs") or {}).get("href", "")
                if href:
                    return f"[{text}]({href})"
        return text
    if t == "hardBreak":
        return "\n"
    if t == "mention":
        return (node.get("attrs") or {}).get("text", "")
    return "".join(_inline(c) for c in node.get("content") or [])


def _list_lines(node: dict, depth: int) -> list[str]:
    ordered = node.get("type") == "orderedList"
    lines: list[str] = []
    pad = "  " * depth
    for i, item in enumerate(node.get("content") or [], start=1):
        marker = f"{i}. " if ordered else "- "
        first = True
        for child in item.get("content") or []:
            if child.get("type") in ("bulletList", "orderedList"):
                lines.extend(_list_lines(child, depth + 1))
                continue
            text = _block(child).strip("\n")
            for j, part in enumerate(text.split("\n")):
                if first and j == 0:
                    lines.append(f"{pad}{marker}{part}")
                else:
                    lines.append(f"{pad}  {part}" if part else "")
            first = False
        if first:
            lines.append(f"{pad}{marker}".rstrip())
    return lines


def _block(node: dict) -> str:
    t = node.get("type")
    if t == "paragraph":
        return _inline(node) + "\n\n"
    if t == "heading":
        level = int((node.get("attrs") or {}).get("level", 1))
        return "#" * level + " " + _inline(node) + "\n\n"
    if t in ("bulletList", "orderedList"):
        return "\n".join(_list_lines(node, 0)) + "\n\n"
    if t == "codeBlock":
        lang = (node.get("attrs") or {}).get("language") or ""
        return f"```{lang}\n{_inline(node)}\n```\n\n"
    if t in ("doc", "blockquote", "panel", "listItem", "expand"):
        return "".join(_block(c) for c in node.get("content") or [])
    if node.get("content") and any(c.get("type") in _BLOCK_TYPES for c in node["content"]):
        return "".join(_block(c) for c in node["content"])
    return _inline(node)


_BLOCK_TYPES = {"paragraph", "heading", "bulletList", "orderedList", "codeBlock", "blockquote", "panel"}


def adf_to_text(doc: dict | None) -> str:
    """Atlassian Document Format -> plain Markdown-like text; unknown nodes become their text."""
    if not doc:
        return ""
    return _block(doc).strip()


def _text_nodes(lines: list[str]) -> list[dict]:
    out: list[dict] = []
    for i, line in enumerate(lines):
        if i:
            out.append({"type": "hardBreak"})
        if line:
            out.append({"type": "text", "text": line})
    return out


def text_to_adf(text: str) -> dict:
    """Plain text -> ADF: paragraphs, fenced code blocks and `- `/`* ` bullet lists; the rest is text."""
    content: list[dict] = []
    para: list[str] = []
    bullets: list[str] = []

    def flush_para() -> None:
        nodes = _text_nodes(para)
        if any(n["type"] == "text" for n in nodes):
            content.append({"type": "paragraph", "content": nodes})
        para.clear()

    def flush_bullets() -> None:
        items = [
            {"type": "listItem", "content": [{"type": "paragraph", "content": [{"type": "text", "text": b}]}]}
            for b in bullets
            if b
        ]
        if items:
            content.append({"type": "bulletList", "content": items})
        bullets.clear()

    lines = text.replace("\r\n", "\n").split("\n")
    i = 0
    while i < len(lines):
        line = lines[i]
        stripped = line.strip()
        if stripped.startswith("```"):
            flush_para()
            flush_bullets()
            lang = stripped[3:].strip()
            body: list[str] = []
            i += 1
            while i < len(lines) and not lines[i].strip().startswith("```"):
                body.append(lines[i])
                i += 1
            node: dict[str, Any] = {"type": "codeBlock"}
            if lang:
                node["attrs"] = {"language": lang}
            code = "\n".join(body)
            if code:
                node["content"] = [{"type": "text", "text": code}]
            content.append(node)
        elif line.startswith(("- ", "* ")):
            flush_para()
            bullets.append(line[2:].strip())
        elif not stripped:
            flush_para()
            flush_bullets()
        else:
            flush_bullets()
            para.append(line)
        i += 1
    flush_para()
    flush_bullets()
    if not content:
        content.append({"type": "paragraph", "content": []})
    return {"type": "doc", "version": 1, "content": content}


# --- identities and changelog -----------------------------------------------------------------


def _identity(user: dict | None) -> str:
    """Lower-cased email when Jira returns it, otherwise the account id."""
    user = user or {}
    return (user.get("emailAddress") or user.get("accountId") or "").lower()


def status_changer(histories: list[dict], status: str, ignore: str | None = None) -> str | None:
    """Identity of whoever most recently moved an issue into `status`, skipping `ignore`."""
    ign = ignore.lower() if ignore else None
    for h in sorted(histories, key=lambda h: h.get("created", ""), reverse=True):
        if not any(i.get("field") == "status" and i.get("toString") == status for i in h.get("items") or []):
            continue
        author = h.get("author") or {}
        if ign and ign in {(author.get("accountId") or "").lower(), (author.get("emailAddress") or "").lower()}:
            continue
        return _identity(author) or None
    return None


def _jql_quote(s: str) -> str:
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


class JiraClient:
    def __init__(
        self,
        base_url: str,
        email: str,
        token: str,
        project_key: str,
        jql: str = "",
        *,
        http: httpx.Client | None = None,
    ):
        self.base_url = base_url.rstrip("/")
        self.project_key = project_key
        self.jql = jql
        self._http = http or httpx.Client(base_url=f"{self.base_url}/rest/api/3", auth=(email, token), timeout=30)
        self._list_ids: dict[str, str] | None = None
        self._me: str | None = None

    def _req(self, method: str, path: str, **kw):
        r = self._http.request(method, path, **kw)
        if r.status_code >= 400:
            raise JiraError(f"Jira {method} {path} -> {r.status_code}: {r.text[:300]}")
        return r.json() if r.content else None

    # --- statuses --------------------------------------------------------
    def list_ids(self, refresh: bool = False) -> dict[str, str]:
        if self._list_ids is None or refresh:
            ids: dict[str, str] = {}
            for issue_type in self._req("GET", f"/project/{self.project_key}/statuses"):
                for st in issue_type.get("statuses", []):
                    ids.setdefault(st["name"], st["id"])
            self._list_ids = ids
        return self._list_ids

    def card_list(self, card_id: str) -> str | None:
        issue = self._req("GET", f"/issue/{card_id}", params={"fields": "status"})
        return ((issue.get("fields") or {}).get("status") or {}).get("name")

    def ensure_lists(self, names: list[str]) -> list[str]:
        """Statuses can't be created through the API: raises listing the missing ones, else returns []."""
        existing = self.list_ids(refresh=True)
        missing = [n for n in names if n not in existing]
        if missing:
            raise JiraError(
                f"Jira project {self.project_key} has no status {missing} (found: {sorted(existing)}). "
                "Add them to the project's workflow in Jira (Project settings -> Workflows) "
                "or map the stages to existing statuses with the LIST_* settings."
            )
        return []

    def ensure_labels(self, names: list[str], color: str = "sky") -> list[str]:
        """Jira labels are free-form: nothing to create."""
        return []

    # --- issues ----------------------------------------------------------
    def _search_jql(self, status: str) -> str:
        jql = f"project = {_jql_quote(self.project_key)} AND status = {_jql_quote(status)}"
        if self.jql.strip():
            jql += f" AND ({self.jql.strip()})"
        return jql + " ORDER BY Rank ASC"

    def cards_in(self, list_name: str) -> list[Ticket]:
        """Issues in a status, in rank order (summary form, without description or comments)."""
        body: dict[str, Any] = {
            "jql": self._search_jql(list_name),
            "fields": ["summary", "labels", "status"],
            "maxResults": PAGE,
        }
        tickets: list[Ticket] = []
        while True:
            page = self._req("POST", "/search/jql", json=body)
            for issue in page.get("issues", []):
                tickets.append(self._to_ticket(issue))
            token = page.get("nextPageToken")
            if not token:
                return tickets
            body = {**body, "nextPageToken": token}

    def _to_ticket(self, issue: dict, description: str = "") -> Ticket:
        f = issue.get("fields") or {}
        key = issue["key"]
        return Ticket(
            id=key,
            short_id=key,
            title=f.get("summary") or "",
            description=description,
            url=f"{self.base_url}/browse/{key}",
            labels=list(f.get("labels") or []),
        )

    def get_ticket(self, card_id: str) -> Ticket:
        issue = self._req("GET", f"/issue/{card_id}", params={"fields": "summary,description,labels,comment"})
        t = self._to_ticket(issue, adf_to_text((issue.get("fields") or {}).get("description")))
        embedded = (issue.get("fields") or {}).get("comment") or {}
        raw = list(embedded.get("comments") or [])
        if embedded.get("total", len(raw)) > len(raw):
            raw = []
            start = 0
            while True:
                page = self._req("GET", f"/issue/{card_id}/comment", params={"startAt": start, "maxResults": PAGE})
                got = page.get("comments") or []
                raw.extend(got)
                start += len(got)
                if not got or start >= page.get("total", 0):
                    break
        raw.sort(key=lambda c: c.get("created", ""))
        me = self.me() if raw else ""  # one cached request; lets us recognise our own comments
        t.comments = [self._to_comment(c, me) for c in raw]
        return t

    def _to_comment(self, c: dict, me: str) -> Comment:
        author = c.get("author") or {}
        username = _identity(author)
        if me and (author.get("accountId") or "").lower() == me:
            username = me  # our own comments, whichever identity Jira shows
        return Comment(
            author=author.get("displayName") or "unknown",
            text=adf_to_text(c.get("body")),
            date=(c.get("created") or "")[:16].replace("T", " "),
            username=username,
        )

    def comment(self, card_id: str, text: str) -> None:
        self._req("POST", f"/issue/{card_id}/comment", json={"body": text_to_adf(text[:COMMENT_LIMIT])})

    def transitions(self, card_id: str) -> dict[str, str]:
        """Target status name -> transition id for the transitions available from the current status."""
        data = self._req("GET", f"/issue/{card_id}/transitions") or {}
        return {t["to"]["name"]: t["id"] for t in data.get("transitions", [])}

    def move(self, card_id: str, list_name: str, *, top: bool = True) -> None:
        """Transition the issue to the status `list_name` (matched case-insensitively).

        `top` is ignored: the issue's Rank is not changed."""
        current = self.card_list(card_id)
        if current and current.lower() == list_name.lower():
            return
        reachable = self.transitions(card_id)
        for name, tid in reachable.items():
            if name.lower() == list_name.lower():
                self._req("POST", f"/issue/{card_id}/transitions", json={"transition": {"id": tid}})
                return
        raise JiraError(
            f"Cannot move {card_id} to {list_name!r}: no transition leads there from its current status "
            f"{current!r}; reachable statuses: {sorted(reachable)}. Allow the transition in the workflow."
        )

    def queued_by(self, card_id: str, list_name: str, ignore: str | None = None) -> str | None:
        """Identity (email if Jira shows it, else account id) of whoever last moved the issue to `list_name`."""
        histories: list[dict] = []
        start = 0
        while True:
            page = self._req("GET", f"/issue/{card_id}/changelog", params={"startAt": start, "maxResults": PAGE})
            got = page.get("values") or []
            histories.extend(got)
            start += len(got)
            if page.get("isLast", True) or not got:
                break
        return status_changer(histories, list_name, ignore)

    def me(self) -> str:
        """Lower-cased account id of the user the API token belongs to."""
        if self._me is None:
            self._me = self._req("GET", "/myself")["accountId"].lower()
        return self._me
