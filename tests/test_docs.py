import re
import tomllib
from pathlib import Path

import yaml

from lights_out.core import config as cfg_mod

ROOT = Path(__file__).parents[1]
DOCS = ROOT / "docs"
CONFIG_DOC = (DOCS / "configuration.md").read_text()
SITE_URL = "https://davideganna.github.io/lights-out/"


def _missing(names):
    return sorted(n for n in set(names) if n not in CONFIG_DOC)


def test_every_get_setting_is_documented():
    source = (ROOT / "src/lights_out/core/config.py").read_text()
    names = set(re.findall(r'_get\(\s*"([A-Z][A-Z0-9_]*)"', source))
    assert names
    assert not _missing(names), f"missing from docs/configuration.md: {_missing(names)}"


def test_every_other_setting_is_documented():
    names = [k.upper() for k, _d, _kind in cfg_mod._SETTINGS]
    names += ["REPO_LABELS", "LIGHTS_OUT_CONFIG"]
    names += [f"LIST_{n.upper()}" for n in cfg_mod.Lists().__dict__]
    names += list(cfg_mod._DISPLAY_SECRETS) + list(cfg_mod._ORCHESTRATOR_SECRETS)
    assert not _missing(names), f"missing from docs/configuration.md: {_missing(names)}"


def test_secrets_are_marked_secret_in_the_tables():
    for name in cfg_mod._DISPLAY_SECRETS:
        rows = [ln for ln in CONFIG_DOC.splitlines() if ln.startswith(f"| `{name}` |")]
        assert len(rows) == 1, name
        assert rows[0].rstrip().endswith("| yes |"), name


def _nav_paths(node):
    if isinstance(node, str):
        return [node] if node.endswith(".md") else []
    if isinstance(node, dict):
        return [p for v in node.values() for p in _nav_paths(v)]
    if isinstance(node, list):
        return [p for v in node for p in _nav_paths(v)]
    return []


def test_nav_matches_docs_files():
    conf = yaml.safe_load((ROOT / "mkdocs.yml").read_text())
    assert conf["theme"]["name"] == "material"
    listed = _nav_paths(conf["nav"])
    for p in listed:
        assert (DOCS / p).is_file(), p
    assert len(listed) == len(set(listed))
    assert set(listed) == {str(p.relative_to(DOCS)) for p in DOCS.rglob("*.md")}


def _workflow():
    wf = yaml.safe_load((ROOT / ".github/workflows/docs.yml").read_text())
    return wf, wf.get("on", wf.get(True))


def test_docs_workflow_triggers_and_permissions():
    wf, on = _workflow()
    assert on["push"]["branches"] == ["main"]
    for event in ("push", "pull_request"):
        assert {"docs/**", "mkdocs.yml"} <= set(on[event]["paths"])
    assert wf["permissions"] == {"contents": "read", "pages": "write", "id-token": "write"}


def test_docs_workflow_builds_strict_and_deploys_only_on_push():
    wf, _ = _workflow()
    steps = wf["jobs"]["build"]["steps"]
    assert any("mkdocs build --strict" in s.get("run", "") for s in steps)
    upload = next(s for s in steps if s.get("uses", "").startswith("actions/upload-pages-artifact"))
    assert upload["if"] == "github.event_name == 'push'"
    deploy = wf["jobs"]["deploy"]
    assert deploy["if"] == "github.event_name == 'push'"
    assert deploy["needs"] == "build"
    assert any(s.get("uses", "").startswith("actions/deploy-pages") for s in deploy["steps"])


def test_docs_workflow_actions_are_pinned_to_major_versions():
    wf, _ = _workflow()
    uses = [s["uses"] for job in wf["jobs"].values() for s in job["steps"] if "uses" in s]
    assert uses
    assert all(re.fullmatch(r"[\w./-]+@v\d+", u) for u in uses), uses


def test_docs_dependencies_stay_out_of_the_runtime_image():
    deps = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["optional-dependencies"]["docs"]
    text = " ".join(deps)
    assert "mkdocs" in text and "mkdocs-material" in text
    dockerfile = (ROOT / "Dockerfile").read_text()
    assert "[docs]" not in dockerfile and "mkdocs" not in dockerfile


def test_install_steps_start_with_a_clone_and_work_in_powershell():
    for path in (ROOT / "README.md", DOCS / "quick-start.md"):
        text = path.read_text()
        assert "git clone https://github.com/davideganna/lights-out" in text, path
        assert "${PWD}:/out" in text, path
        assert "$PWD:/out" not in text, path  # PowerShell reads `$PWD:` as a drive


def test_community_files_exist_and_are_linked():
    readme = (ROOT / "README.md").read_text()
    for name in ("SECURITY.md", "CONTRIBUTING.md"):
        assert (ROOT / name).is_file()
        assert f"({name})" in readme


def test_readme_relative_links_exist():
    readme = (ROOT / "README.md").read_text()
    links = re.findall(r"\]\(((?!https?:|#)[^)]+)\)", readme)
    assert "docs/images/dashboard.png" in links
    for link in links:
        assert (ROOT / link.split("#")[0]).exists(), link


def test_readme_links_to_the_site_and_does_not_duplicate_pages():
    readme = (ROOT / "README.md").read_text()
    assert SITE_URL in readme or "docs/" in readme
    for heading in ("## Configuration file", "## Safety model", "## Using Jira", "## Alerts"):
        assert heading not in readme
