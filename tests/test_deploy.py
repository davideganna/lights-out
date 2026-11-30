"""Static checks of the VPS deployment recipe in deploy/ (no network)."""

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
DEPLOY = ROOT / "deploy"


def _compose():
    return yaml.safe_load((DEPLOY / "docker-compose.yml").read_text())["services"]


def _ports(service):
    """Parse short and long port syntax into (host_ip, published, target)."""
    out = []
    for p in service.get("ports", []):
        if isinstance(p, dict):
            out.append((p.get("host_ip"), int(p["published"]), int(p["target"])))
            continue
        parts = str(p).split("/")[0].split(":")
        if len(parts) == 3:
            out.append((parts[0], int(parts[1]), int(parts[2])))
        else:
            out.append((None, int(parts[0]), int(parts[1])))
    return out


def _caddyfile_lines():
    lines = (DEPLOY / "Caddyfile").read_text().splitlines()
    return [ln.strip() for ln in lines if ln.strip() and not ln.strip().startswith("#")]


def test_lights_out_uses_ghcr_image():
    svc = _compose()["lights-out"]
    assert svc["image"] == "ghcr.io/davideganna/lights-out:latest"
    assert "build" not in svc


def test_only_caddy_publishes_public_ports():
    for name, svc in _compose().items():
        if name == "caddy":
            continue
        for host_ip, _, _ in _ports(svc):
            assert host_ip == "127.0.0.1", name


def test_caddy_publishes_only_80_and_443():
    assert {p for _, p, _ in _ports(_compose()["caddy"])} == {80, 443}


def test_dashboard_localhost_only():
    for host_ip, _, target in _ports(_compose()["lights-out"]):
        if target == 8080:
            assert host_ip == "127.0.0.1"


def test_webhook_port_not_published():
    assert all(t != 8081 for _, _, t in _ports(_compose()["lights-out"]))


def test_lights_out_service_settings():
    svc = _compose()["lights-out"]
    assert svc["restart"] == "unless-stopped"
    env_file = svc["env_file"]
    assert ".env" in ([env_file] if isinstance(env_file, str) else env_file)
    assert any(v.endswith("lights-out.yaml:ro") for v in svc["volumes"])
    assert any(v.split(":")[1] == "/data" for v in svc["volumes"])


def test_caddy_service():
    svc = _compose()["caddy"]
    assert svc["image"].startswith("caddy")
    assert "env_file" not in svc
    targets = [v.split(":")[1] for v in svc["volumes"]]
    assert "/etc/caddy/Caddyfile" in targets
    assert "/data" in targets
    assert "/config" in targets


def test_caddyfile_single_webhook_proxy():
    lines = _caddyfile_lines()
    proxies = [ln for ln in lines if "reverse_proxy" in ln]
    assert len(proxies) == 1
    assert proxies[0].split()[1] == "lights-out:8081"
    handle = lines.index("handle /webhooks/* {")
    assert lines.index(proxies[0]) > handle
    assert lines.index(proxies[0]) < lines.index("}", handle)


def test_caddyfile_404_and_no_dashboard():
    text = "\n".join(_caddyfile_lines())
    assert "respond 404" in text
    assert "8080" not in text
    assert _caddyfile_lines()[0] == "{$PUBLIC_HOST} {"


def test_deploy_readme_linked():
    assert (DEPLOY / "README.md").is_file()
    assert "deploy/README.md" in (ROOT / "README.md").read_text()
