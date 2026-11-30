"""The optional lights-out.yaml and `lights-out config`."""

from __future__ import annotations

import os
from dataclasses import fields
from pathlib import Path

import pytest
import yaml

from lights_out.cli import main
from lights_out.core.config import (
    ALERT_EVENT_NAMES,
    DEFAULT_HUMAN_REVIEW_PATHS,
    FILE_SECRET_KEYS,
    Config,
    ConfigError,
    Lists,
    effective_settings,
    valid_file_keys,
)

ROOT = Path(__file__).resolve().parent.parent
SETTING_VARS = [
    "TRELLO_BOARD_ID", "REPO_LABELS", "ALLOWED_MEMBERS", "DEFAULT_REPO", "MAX_DAY_USD", "MAX_FIX_ATTEMPTS",
    "CHECK_COMMAND", "MERGE_WITHOUT_CI", "HUMAN_REVIEW_PATHS", "ALERT_EVENTS", "PLANNER_EFFORT", "CODER_EFFORT",
    "BASE_BRANCH", "GITHUB_REPO", "CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_API_KEY", "ALERT_WEBHOOK_URL",
    "WEBHOOK_PORT", "PUBLIC_URL", "TRELLO_API_SECRET", "GITHUB_WEBHOOK_SECRET",
    *[f"LIST_{n.upper()}" for n in Lists().__dict__],
]  # fmt: skip


@pytest.fixture
def env(monkeypatch, tmp_path):
    from lights_out.core.config import _SETTINGS

    for k in [name.upper() for name, _, _ in _SETTINGS] + SETTING_VARS:
        monkeypatch.delenv(k, raising=False)
    for k in ("TRELLO_API_KEY", "TRELLO_TOKEN", "GITHUB_TOKEN"):
        monkeypatch.setenv(k, "x")
    monkeypatch.setenv("TRELLO_BOARD_ID", "board")
    monkeypatch.setenv("DEFAULT_REPO", "o/r")
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("LIGHTS_OUT_CONFIG", raising=False)
    monkeypatch.chdir(tmp_path)
    return monkeypatch


def write(env, tmp_path, content) -> Path:
    path = tmp_path / "conf.yaml"
    path.write_text(content if isinstance(content, str) else yaml.safe_dump(content))
    env.setenv("LIGHTS_OUT_CONFIG", str(path))
    return path


def load() -> Config:
    return Config.from_env(scrub_secrets=False)


def test_value_from_file(env, tmp_path):
    env.delenv("TRELLO_BOARD_ID")
    write(env, tmp_path, {"max_day_usd": 7, "check_command": "just test", "trello_board_id": "b1"})
    cfg = load()
    assert (cfg.max_day_usd, cfg.check_command, cfg.trello_board_id) == (7.0, "just test", "b1")


def test_env_overrides_file_and_default_applies(env, tmp_path):
    write(env, tmp_path, {"max_day_usd": 7.5, "check_command": "x"})
    env.setenv("MAX_DAY_USD", "9")
    cfg = load()
    assert cfg.max_day_usd == 9.0
    assert cfg.check_command == "x"
    assert cfg.base_branch == "main"


def test_empty_env_var_still_wins(env, tmp_path):
    write(env, tmp_path, {"human_review_paths": ["a/**"], "lists": {"triaged": "T"}})
    env.setenv("HUMAN_REVIEW_PATHS", "")
    env.setenv("LIST_TRIAGED", "")
    cfg = load()
    assert cfg.human_review_paths == []
    assert cfg.lists.triaged == ""


def test_lists_and_repos(env, tmp_path):
    write(env, tmp_path, {"lists": {"ready": "Todo", "needs_info": "Ask"}, "repos": {"Web": "acme/web"}})
    env.setenv("LIST_READY", "Queue")
    cfg = load()
    assert cfg.lists.ready == "Queue"
    assert cfg.lists.needs_info == "Ask"
    assert cfg.lists.done == "Done"
    assert cfg.repo_labels == {"web": "acme/web"}


@pytest.mark.parametrize("repos", [{"a": "not-a-repo"}, {"A": "o/r", "a": "o/s"}])
def test_bad_repos(env, tmp_path, repos):
    write(env, tmp_path, {"repos": repos})
    with pytest.raises(ConfigError):
        load()


def test_list_settings(env, tmp_path):
    write(
        env,
        tmp_path,
        {"allowed_members": ["@Alice", "bob", "alice"], "human_review_paths": ["x/**"], "alert_events": ["Failed"]},
    )
    cfg = load()
    assert cfg.allowed_members == ["alice", "bob"]
    assert cfg.human_review_paths == ["x/**"]
    assert cfg.alert_events == ["failed"]


def test_empty_alert_events_means_all(env, tmp_path):
    write(env, tmp_path, {"alert_events": []})
    assert load().alert_events == list(ALERT_EVENT_NAMES)


def test_unknown_alert_event_and_effort(env, tmp_path):
    write(env, tmp_path, {"alert_events": ["nope"]})
    with pytest.raises(ConfigError, match="nope"):
        load()
    write(env, tmp_path, {"coder_effort": "extreme"})
    with pytest.raises(ConfigError, match="extreme"):
        load()


@pytest.mark.parametrize("key", FILE_SECRET_KEYS)
def test_secret_in_file(env, tmp_path, key):
    write(env, tmp_path, {key.upper(): "s3cret"})
    with pytest.raises(ConfigError, match=r"\.env") as e:
        load()
    assert "s3cret" not in str(e.value)


def test_unknown_keys_list_valid_keys(env, tmp_path):
    write(env, tmp_path, {"max_dya_usd": 1})
    with pytest.raises(ConfigError) as e:
        load()
    assert "max_dya_usd" in str(e.value) and "max_day_usd" in str(e.value)
    write(env, tmp_path, {"lists": {"redy": "x"}})
    with pytest.raises(ConfigError) as e:
        load()
    assert "redy" in str(e.value) and "ready" in str(e.value)


@pytest.mark.parametrize(
    "key,value",
    [
        ("max_day_usd", "lots"),
        ("max_day_usd", True),
        ("max_fix_attempts", True),
        ("max_fix_attempts", 1.5),
        ("allowed_members", "alice"),
        ("human_review_paths", [1]),
        ("merge_without_ci", "yes"),
        ("check_command", 5),
        ("repos", ["a"]),
    ],
)
def test_wrong_types_name_the_key(env, tmp_path, key, value):
    write(env, tmp_path, {key: value})
    with pytest.raises(ConfigError, match=key):
        load()


def test_wrong_type_in_lists(env, tmp_path):
    write(env, tmp_path, {"lists": {"ready": 5}})
    with pytest.raises(ConfigError, match=r"lists\.ready"):
        load()


def test_empty_file_ok(env, tmp_path):
    write(env, tmp_path, "")
    assert load().max_day_usd == 50.0


@pytest.mark.parametrize("content", ["a: [", "- a\n- b\n"])
def test_bad_yaml_and_non_mapping(env, tmp_path, content):
    path = write(env, tmp_path, content)
    with pytest.raises(ConfigError, match=str(path)):
        load()


def test_missing_default_file_ok_explicit_missing_is_error(env, tmp_path):
    assert load().max_day_usd == 50.0
    env.setenv("LIGHTS_OUT_CONFIG", str(tmp_path / "nope.yaml"))
    with pytest.raises(ConfigError, match="nope.yaml"):
        load()


def test_default_file_in_working_directory(env, tmp_path):
    (tmp_path / "lights-out.yaml").write_text("base_branch: dev\n")
    assert load().base_branch == "dev"


def test_config_command_sources_and_hidden_secrets(env, tmp_path, capsys):
    for k in ("TRELLO_API_KEY", "TRELLO_TOKEN", "GITHUB_TOKEN", "DEFAULT_REPO"):
        env.delenv(k)
    write(env, tmp_path, {"check_command": "just test", "repos": {"web": "a/b"}, "lists": {"ready": "Todo"}})
    env.setenv("MAX_DAY_USD", "3")
    env.setenv("ANTHROPIC_API_KEY", "sk-very-secret")
    assert main(["config"]) == 0
    out = capsys.readouterr().out
    assert "max_day_usd = 3.0  [env]" in out
    assert "check_command = just test  [file]" in out
    assert "repos = web=a/b  [file]" in out
    assert "lists.ready = Todo  [file]" in out
    assert "base_branch = main  [default]" in out
    assert "anthropic_api_key = set  [env]" in out
    assert "github_token = not set  [default]" in out
    assert "sk-very-secret" not in out
    assert not (tmp_path / "data").exists()


def test_config_command_bad_file_exits_2(env, tmp_path, capsys):
    write(env, tmp_path, {"bogus": 1})
    assert main(["config"]) == 2
    assert "Configuration error" in capsys.readouterr().err


def test_effective_settings_covers_every_field(env):
    keys = {k for k, _, _ in effective_settings({})}
    skipped = {"repo_labels", "repo_overrides", "lists", "git_author_configured"}
    expected = {f.name for f in fields(Config)} - skipped | {"repos"}
    expected = {k for k in expected if k not in FILE_SECRET_KEYS}
    assert expected <= keys


def test_example_file(env):
    path = ROOT / "lights-out.example.yaml"
    env.setenv("LIGHTS_OUT_CONFIG", str(path))
    data = yaml.safe_load(path.read_text())
    flat = {k for k in data if k != "lists"} | {f"lists.{k}" for k in data["lists"]}
    expected = set(valid_file_keys()) - {"lists"} | {f"lists.{n}" for n in Lists().__dict__}
    assert flat == expected
    cfg = load()
    default = Config(trello_api_key="x", trello_token="x", trello_board_id="", github_token="x")
    for f in fields(Config):
        if f.name in FILE_SECRET_KEYS or f.name in (
            "repo_labels",
            "repo_overrides",
            "trello_board_id",
            "default_repo",
            "data_dir",
            "agent_user",
            "git_author_configured",  # derived: the example file does set the author
        ):
            continue
        assert getattr(cfg, f.name) == getattr(default, f.name), f.name
    assert cfg.human_review_paths == list(DEFAULT_HUMAN_REVIEW_PATHS)
    assert cfg.repo_labels == {"my-app": "your-org/my-app"}


def test_github_app_id_in_file_is_a_secret_error(env, tmp_path):
    path = tmp_path / "c.yaml"
    path.write_text("github_app_id: '1'\n")
    env.setenv("LIGHTS_OUT_CONFIG", str(path))
    with pytest.raises(ConfigError, match="move it to .env"):
        load()


# --- per-repository overrides ---------------------------------------------------------------------
REPOS_FILE = {
    "repos": {
        "lights-out": "davideganna/lights-out",
        "web": {
            "repo": "acme/web",
            "base_branch": "develop",
            "check_command": "npm run check",
            "human_review_paths": ["migrations/**"],
            "max_auto_merge_lines": 200,
            "merge_without_ci": True,
            "check_timeout_s": 1800,
            "max_ticket_usd": 3,
        },
    }
}


def test_parses_both_repo_forms(env, tmp_path):
    write(env, tmp_path, REPOS_FILE)
    cfg = load()
    assert cfg.repo_labels == {"lights-out": "davideganna/lights-out", "web": "acme/web"}
    assert cfg.repo_overrides == {
        "acme/web": {
            "base_branch": "develop",
            "check_command": "npm run check",
            "human_review_paths": ["migrations/**"],
            "max_auto_merge_lines": 200,
            "merge_without_ci": True,
            "check_timeout_s": 1800,
            "max_ticket_usd": 3.0,
        }
    }


def test_forbidden_override_key(env, tmp_path):
    write(env, tmp_path, {"repos": {"web": {"repo": "acme/web", "poll_seconds": 1}}})
    with pytest.raises(ConfigError) as e:
        load()
    assert "web" in str(e.value) and "acme/web" in str(e.value) and "base_branch" in str(e.value)


@pytest.mark.parametrize(
    "entry, needle",
    [
        ({"base_branch": "x"}, "repo"),
        ({"repo": "nope", "base_branch": "x"}, "repo"),
        ({"repo": "a/b", "check_timeout_s": "soon"}, "check_timeout_s"),
        ({"repo": "a/b", "merge_without_ci": "yes"}, "merge_without_ci"),
    ],
)
def test_bad_override_entries(env, tmp_path, entry, needle):
    write(env, tmp_path, {"repos": {"web": entry}})
    with pytest.raises(ConfigError, match=needle):
        load()


def test_same_repo_with_overrides_twice(env, tmp_path):
    entry = {"repo": "a/b", "base_branch": "x"}
    write(env, tmp_path, {"repos": {"one": entry, "two": dict(entry)}})
    with pytest.raises(ConfigError, match="more than once"):
        load()


def test_for_repo(env, tmp_path):
    write(env, tmp_path, REPOS_FILE)
    cfg = load()
    before = list(cfg.human_review_paths)
    web = cfg.for_repo("acme/web")
    assert web.base_branch == "develop" and web.check_command == "npm run check"
    assert web.human_review_paths == ["migrations/**"] and web.merge_without_ci is True
    assert web.max_ticket_usd == 3.0
    web.human_review_paths.append("x")
    assert cfg.base_branch == "main" and cfg.check_command == "make check"
    assert cfg.human_review_paths == before and cfg.merge_without_ci is False
    assert cfg.repo_overrides["acme/web"]["human_review_paths"] == ["migrations/**"]
    assert cfg.for_repo("davideganna/lights-out") is cfg
    assert cfg.for_repo("unknown/repo") is cfg


def test_repo_labels_env_wins_and_warns(env, tmp_path, capsys):
    write(env, tmp_path, REPOS_FILE)
    env.setenv("REPO_LABELS", "web=acme/web")
    cfg = load()
    assert cfg.repo_overrides == {} and cfg.for_repo("acme/web").base_branch == "main"
    assert main(["config"]) == 0
    cap = capsys.readouterr()
    assert "Warning: REPO_LABELS is set" in cap.err and "conf.yaml" in cap.err
    assert "repos.web." not in cap.out


def test_config_shows_overrides_without_warning(env, tmp_path, capsys):
    write(env, tmp_path, REPOS_FILE)
    assert main(["config"]) == 0
    cap = capsys.readouterr()
    assert "repos.web.base_branch = develop  [file]" in cap.out
    assert "repos.web.human_review_paths = migrations/**  [file]" in cap.out
    assert "repos.web.merge_without_ci = true  [file]" in cap.out
    assert "repos = lights-out=davideganna/lights-out,web=acme/web  [file]" in cap.out
    assert cap.err == ""


def test_env_labels_without_file_overrides_do_not_warn(env, tmp_path, capsys):
    write(env, tmp_path, {"repos": {"web": "acme/web"}})
    env.setenv("REPO_LABELS", "web=acme/web")
    assert main(["config"]) == 0
    assert capsys.readouterr().err == ""


def test_cli_workspace_uses_repo_base_branch(env, tmp_path):
    from lights_out.cli import _workspace
    from lights_out.core.routing import Route
    from lights_out.integrations.github_auth import StaticTokenProvider

    write(env, tmp_path, REPOS_FILE)
    cfg = load()
    provider = StaticTokenProvider("t")
    assert _workspace(cfg, "x", Route("web", "acme/web"), provider).base_branch == "develop"
    assert _workspace(cfg, "y", Route("lights-out", "davideganna/lights-out"), provider).base_branch == "main"


def test_tracker_default_is_trello(env):
    assert load().tracker == "trello"


def test_tracker_invalid_value_is_an_error(env):
    env.setenv("TRACKER", "asana")
    with pytest.raises(ConfigError, match="TRACKER"):
        load()


def test_tracker_normalised_and_from_file(env, tmp_path):
    write(env, tmp_path, {"tracker": " Trello "})
    assert load().tracker == "trello"


# --- TRACKER=jira ---------------------------------------------------------------------------------
@pytest.fixture
def jira_env(env):
    for k in ("TRELLO_API_KEY", "TRELLO_TOKEN", "TRELLO_BOARD_ID"):
        env.delenv(k)
    env.setenv("TRACKER", "jira")
    env.setenv("JIRA_BASE_URL", "https://acme.atlassian.net/")
    env.setenv("JIRA_EMAIL", "bot@example.com")
    env.setenv("JIRA_API_TOKEN", "jira-secret")
    env.setenv("JIRA_PROJECT_KEY", "LO")
    return env


def test_jira_loads_without_trello_settings(jira_env):
    cfg = load()
    assert cfg.tracker == "jira"
    assert cfg.jira_base_url == "https://acme.atlassian.net"  # trailing slash stripped
    assert (cfg.jira_email, cfg.jira_project_key, cfg.jira_jql) == ("bot@example.com", "LO", "")
    assert cfg.jira_api_token == "jira-secret" and "jira-secret" not in repr(cfg)
    assert cfg.trello_board_id == ""


@pytest.mark.parametrize("name", ["JIRA_BASE_URL", "JIRA_EMAIL", "JIRA_API_TOKEN", "JIRA_PROJECT_KEY"])
def test_jira_missing_setting_is_named(jira_env, name):
    jira_env.delenv(name)
    with pytest.raises(ConfigError, match=name):
        load()


def test_jira_base_url_must_be_https(jira_env):
    jira_env.setenv("JIRA_BASE_URL", "http://acme.atlassian.net")
    with pytest.raises(ConfigError, match="https"):
        load()


def test_jira_settings_from_file_but_token_only_from_env(jira_env, tmp_path):
    jira_env.delenv("JIRA_PROJECT_KEY")
    write(jira_env, tmp_path, {"jira_project_key": "AB", "jira_jql": "issuetype = Task"})
    cfg = load()
    assert (cfg.jira_project_key, cfg.jira_jql) == ("AB", "issuetype = Task")
    write(jira_env, tmp_path, {"jira_api_token": "x"})
    with pytest.raises(ConfigError, match="JIRA_API_TOKEN"):
        load()


def test_jira_token_is_scrubbed_from_the_environment(jira_env):
    import os

    Config.from_env()
    assert "JIRA_API_TOKEN" not in os.environ


def test_trello_still_requires_its_settings(env):
    env.delenv("TRELLO_TOKEN")
    with pytest.raises(ConfigError, match="TRELLO_TOKEN"):
        load()


# --- Webhook settings ---------------------------------------------------------------------------


@pytest.fixture
def wh_env(env):
    env.setenv("WEBHOOK_PORT", "8081")
    env.setenv("PUBLIC_URL", "https://lo.example.com/")
    env.setenv("TRELLO_API_SECRET", "s3cret")
    return env


def test_webhooks_off_by_default(env):
    cfg = load()
    assert cfg.webhook_port == 0 and cfg.public_url == ""


def test_empty_webhook_port_is_off(env):
    env.setenv("WEBHOOK_PORT", "  ")
    assert load().webhook_port == 0


def test_webhook_settings_valid(wh_env):
    cfg = load()
    assert cfg.webhook_port == 8081
    assert cfg.public_url == "https://lo.example.com"
    assert cfg.webhook_callback_url == "https://lo.example.com/webhooks/trello"
    assert "s3cret" not in repr(cfg)


def test_webhook_port_requires_public_url(wh_env):
    wh_env.setenv("PUBLIC_URL", "")
    with pytest.raises(ConfigError, match="PUBLIC_URL"):
        load()


def test_webhook_port_requires_secret(wh_env):
    wh_env.delenv("TRELLO_API_SECRET")
    with pytest.raises(ConfigError, match="TRELLO_API_SECRET"):
        load()


def test_public_url_needs_scheme(wh_env):
    wh_env.setenv("PUBLIC_URL", "lo.example.com")
    with pytest.raises(ConfigError, match="http"):
        load()


def test_webhook_port_must_differ_from_report_port(wh_env):
    wh_env.setenv("REPORT_PORT", "8081")
    with pytest.raises(ConfigError, match="REPORT_PORT"):
        load()


def test_webhooks_reject_jira(wh_env):
    wh_env.setenv("TRACKER", "jira")
    wh_env.setenv("JIRA_API_TOKEN", "x")
    wh_env.setenv("JIRA_BASE_URL", "https://x.atlassian.net")
    wh_env.setenv("JIRA_EMAIL", "a@b.c")
    wh_env.setenv("JIRA_PROJECT_KEY", "P")
    with pytest.raises(ConfigError, match="Trello only"):
        load()


@pytest.mark.parametrize("value", ["70000", "-1"])
def test_webhook_port_out_of_range(env, value):
    env.setenv("WEBHOOK_PORT", value)
    with pytest.raises(ConfigError, match="WEBHOOK_PORT"):
        load()


def test_webhook_port_from_file_must_be_int(env, tmp_path):
    write(env, tmp_path, {"webhook_port": "8081"})
    with pytest.raises(ConfigError, match="webhook_port"):
        load()
    write(env, tmp_path, {"webhook_port": 99999})
    with pytest.raises(ConfigError, match="WEBHOOK_PORT"):
        load()


def test_trello_api_secret_scrubbed_and_hidden(wh_env):
    import os

    Config.from_env()
    assert "TRELLO_API_SECRET" not in os.environ


def test_trello_api_secret_display(env):
    env.setenv("TRELLO_API_SECRET", "s3cret")
    shown = {k: v for k, v, _ in effective_settings(os.environ)}
    assert shown["trello_api_secret"] == "set"
    env.delenv("TRELLO_API_SECRET")
    shown = {k: v for k, v, _ in effective_settings(os.environ)}
    assert shown["trello_api_secret"] == "not set"


def test_github_webhook_secret_loaded_scrubbed_and_hidden(wh_env):
    wh_env.setenv("GITHUB_WEBHOOK_SECRET", "gh-s3cret")
    cfg = Config.from_env()
    assert cfg.github_webhook_secret == "gh-s3cret"
    assert "gh-s3cret" not in repr(cfg)
    assert "GITHUB_WEBHOOK_SECRET" not in os.environ
    wh_env.setenv("GITHUB_WEBHOOK_SECRET", "gh-s3cret")
    shown = {k: v for k, v, _ in effective_settings(os.environ)}
    assert shown["github_webhook_secret"] == "set"


def test_github_webhook_secret_is_optional(wh_env):
    assert load().github_webhook_secret == ""
