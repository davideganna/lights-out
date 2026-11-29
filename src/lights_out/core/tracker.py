"""The issue-tracker interface the pipeline, scheduler, PR watcher and CLI depend on."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from .config import Config, ConfigError
from .models import Ticket

TRACKERS = ("trello", "jira")


class TrackerError(RuntimeError):
    """Base class of errors raised by tracker adapters."""


@runtime_checkable
class Tracker(Protocol):
    """Where tickets live. A tracker organises tickets into named columns (statuses)."""

    def list_ids(self, refresh: bool = False) -> dict[str, str]:
        """Map each column (status) name to its id; `refresh` bypasses any cache."""
        ...

    def card_list(self, card_id: str) -> str | None:
        """Name of the column the ticket is currently in, or None if unknown."""
        ...

    def ensure_lists(self, names: list[str]) -> list[str]:
        """Create the columns that don't exist yet; returns the names created."""
        ...

    def ensure_labels(self, names: list[str], color: str = "sky") -> list[str]:
        """Create the labels that don't exist yet; returns the names created."""
        ...

    def cards_in(self, list_name: str) -> list[Ticket]:
        """The tickets in a column, in board order (summary form, without comments)."""
        ...

    def get_ticket(self, card_id: str) -> Ticket:
        """A ticket with its full details: description, checklists and comments."""
        ...

    def queued_by(self, card_id: str, list_name: str, ignore: str | None = None) -> str | None:
        """Username of whoever moved the ticket into the column, skipping `ignore`; None if unknown."""
        ...

    def me(self) -> str:
        """Username of the account the credentials belong to."""
        ...

    def move(self, card_id: str, list_name: str, *, top: bool = True) -> None:
        """Move the ticket to a column, to the top of it unless `top` is False."""
        ...

    def comment(self, card_id: str, text: str) -> None:
        """Add a comment to the ticket."""
        ...


def make_tracker(cfg: Config) -> Tracker:
    """Build the tracker selected by `cfg.tracker`."""
    if cfg.tracker == "trello":
        from ..integrations.trello import TrelloClient  # deferred: core must not import integrations eagerly

        return TrelloClient(cfg.trello_api_key, cfg.trello_token, cfg.trello_board_id)
    if cfg.tracker == "jira":
        from ..integrations.jira import JiraClient

        return JiraClient(cfg.jira_base_url, cfg.jira_email, cfg.jira_api_token, cfg.jira_project_key, cfg.jira_jql)
    raise ConfigError(f"Unknown TRACKER {cfg.tracker!r}; valid values: {', '.join(TRACKERS)}")
