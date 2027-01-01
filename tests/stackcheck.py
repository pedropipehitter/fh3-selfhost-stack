#!/usr/bin/env python3
"""Start one stack from a throwaway copy of this repo and check that it works.

    python3 tests/stackcheck.py <stack> [name=version ...]

With name=version the copy uses that version instead of the pinned one, for
example: python3 tests/stackcheck.py knowledge tika=3.4.0.0

Exit codes: 0 works, 1 does not work, 3 could not tell (a download failed).

The copy has its own project names, network and volumes, publishes one port on
localhost, and everything it created is removed at the end. Its containers tell
a Traefik or Watchtower you already run to leave them alone, and the test
Traefik reads its routes from a file, so neither side sees the other. Portainer
and Dozzle still mount the Docker socket, as they do in the stack.

Only on a GitHub runner, the infra check also lets Traefik find containers
through Docker and runs Watchtower once. Elsewhere those two parts are skipped.
"""
import base64
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import uuid
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEPS = json.loads((ROOT / "tests" / "deps.json").read_text())
PREFIX = "stackcheck"
DOMAIN = "stack.test"
PASSWORD = "stackcheck-password-0123456789"
NEEDS = {  # stacks that must be up before the one being checked
    "analytics": ["databases"],
    "knowledge": ["databases"],
    "workflow": ["databases"],
}
WORKS, BROKEN, UNKNOWN = 0, 1, 3
# What a failed download looks like inside an image build. A 404 is not one: the
# version exists and its file has moved, which is a change to report.
NETWORK = re.compile(r"wget: (?!server returned error: HTTP/[\d.]+ 404)|temporary error|network error|i/o timeout|TLS handshake|"
                     r"[Cc]onnection (reset|refused|timed out)|toomanyrequests|failed to resolve source metadata")


class Broken(Exception):
    """The stack does not do what we rely on."""


class CannotTell(Exception):
    """A download failed, so this says nothing about the stack."""


# --- versions ---------------------------------------------------------------

def version_files(root):
    return sorted(root.glob("stacks/*/docker-compose.yml")) + sorted(root.glob("services/*/Dockerfile"))


def image_pattern(image):
    """Matches `image:` and `FROM` lines for one image. Group 2 is its tag or digest."""
    return re.compile(r"((?:image:|FROM)\s+" + re.escape(image) + r"(?::|(?=@)))([^\s]+)")


GH_PATTERN = re.compile(r"(GH_VERSION=)([\d.]+)")


def patterns(dep):
    return [GH_PATTERN] if "github" in dep else [image_pattern(i) for i in dep["images"]]


def pinned(dep, root=ROOT):
    """The one version this repo uses for a dependency."""
    found = {m[2] for p in patterns(dep) for f in version_files(root) for m in p.finditer(f.read_text())}
    if len(found) != 1:
        raise ValueError(f"{dep['name']}: expected one version, found {sorted(found)}")
    return found.pop()


def set_version(dep, version, root):
    for path in version_files(root):
        text = path.read_text()
        for p in patterns(dep):
            text = p.sub(lambda m: m[1] + version, text)
        path.write_text(text)


# --- running ----------------------------------------------------------------

def run(*cmd, check=True, cwd=None, timeout=600):
    r = subprocess.run(cmd, capture_output=True, text=True, cwd=cwd, timeout=timeout)
    if check and r.returncode:
        raise Broken(f"{' '.join(cmd[:8])} ... failed:\n{(r.stdout + r.stderr)[-3000:]}")
    return r.stdout + r.stderr


def download(*cmd):
    for attempt in range(3):
        try:
            return run(*cmd)
        except (Broken, subprocess.TimeoutExpired) as e:
            error = e
            time.sleep(10 * (attempt + 1))
    raise CannotTell(f"download failed three times: {error}")


class Stack:
    def __init__(self, name, versions):
        self.name = name
        self.dir = Path(tempfile.mkdtemp(prefix=PREFIX + "-"))
        self.root = self.dir / "repo"
        self.started = []
        shutil.copytree(ROOT, self.root, symlinks=True, ignore=shutil.ignore_patterns(
            ".git", ".env", "backups", "workspace", "lpm", "*.json", "*.pem"))
        for dep in DEPS:
            if dep["name"] in versions:
                set_version(dep, versions[dep["name"]], self.root)
        for path in self.root.glob("stacks/*/docker-compose.yml"):
            path.write_text(path.read_text().replace("traefik_net", PREFIX + "_net"))
        backup = self.root / "scripts/backup-postgres.sh"
        backup.write_text(backup.read_text().replace("compose.project=$1", f"compose.project={PREFIX}-$1"))
        env = re.sub(r"(?m)^(\w*(?:PASSWORD|SECRET|KEY)\w*)=$", rf"\1={PASSWORD}", (self.root / ".env.example").read_text())
        (self.root / ".env").write_text(re.sub(r"(?m)^DOMAIN_NAME=.*", f"DOMAIN_NAME={DOMAIN}", env))
        for stack in self.root.glob("stacks/*"):
            (stack / ".env").symlink_to("../../.env")
        # A runner is empty, so the infra check may use Docker discovery there.
        self.isolated = not (name == "infra" and os.environ.get("GITHUB_ACTIONS"))
        self.isolate()

    def isolate(self):
        """Write an override per stack so that nothing outside the copy reacts to it."""
        stacks = sorted(p.name for p in (self.root / "stacks").iterdir() if p.is_dir())
        services = {stack: self.services(stack, override=False) for stack in stacks}
        routes = {"routers": {}, "services": {}}
        for found in services.values():
            for name, service in found.items():
                add_route(routes, name, service.get("labels") or {})
        (self.root / "routes.yml").write_text(json.dumps({"http": routes}))  # JSON is valid YAML
        ignore = {"traefik.enable": "false", "com.centurylinklabs.watchtower.enable": "false"}
        for stack, found in services.items():
            lines = ["services:"]
            for name, service in found.items():
                # Only Traefik publishes a port, on a free one chosen by Docker.
                ports = '!override ["127.0.0.1::80"]' if name == "traefik" else "!reset []"
                lines += [f"  {name}:", f"    ports: {ports}"]
                if self.isolated:
                    lines.append(f"    labels: !override {json.dumps(ignore)}")
                if self.isolated and name == "traefik":
                    command = [c for c in service["command"] if not c.startswith("--providers.docker")]
                    command.append("--providers.file.filename=/etc/traefik/routes.yml")
                    volumes = ["traefik_data:/letsencrypt", f"{self.root}/routes.yml:/etc/traefik/routes.yml:ro"]
                    lines += [f"    command: !override {json.dumps(command)}",
                              f"    volumes: !override {json.dumps(volumes)}"]
            (self.root / f"stacks/{stack}/isolate.yml").write_text("\n".join(lines) + "\n")

    def compose(self, stack, *args, override=True, **kw):
        files = ["-f", str(self.root / f"stacks/{stack}/docker-compose.yml")]
        if override:
            files += ["-f", str(self.root / f"stacks/{stack}/isolate.yml")]
        return run("docker", "compose", "-p", f"{PREFIX}-{stack}", *files, *args, **kw)

    def config(self, stack, **kw):
        return json.loads(self.compose(stack, "config", "--format", "json", **kw))

    def services(self, stack, **kw):
        return self.config(stack, **kw)["services"]

    def fetch(self, stack, services):
        """Download everything first, so a registry problem is never called a break."""
        for name in services:
            image = self.services(stack)[name].get("image")
            if image:
                download("docker", "pull", "-q", image)
        if "n8n" in services:
            for base in re.findall(r"(?m)^FROM (\S+)", (self.root / "services/n8n/Dockerfile").read_text()):
                download("docker", "pull", "-q", base)

    def up(self, stack, *services, wait=True):
        services = services or tuple(self.services(stack))
        self.fetch(stack, services)
        self.started.append(stack)
        if "n8n" in services:
            try:
                self.compose(stack, "build", "--no-cache", timeout=900)
            except Broken as e:
                if NETWORK.search(str(e)):
                    raise CannotTell(f"download failed during the image build: {e}")
                raise
        self.compose(stack, "up", "-d", *services)
        if wait:
            self.settle(stack)

    def settle(self, stack, seconds=180):
        """Wait until every container is up (and healthy, if it says) or has finished cleanly."""
        def ready():
            rows = [json.loads(l) for l in self.compose(stack, "ps", "-a", "--format", "json").splitlines() if l.startswith("{")]
            waiting = [f"{r['Service']}: {r['Status']}" for r in rows
                       if not (r["State"] == "running" and r.get("Health") in ("", "healthy")
                               or r["State"] == "exited" and r["ExitCode"] == 0)]
            if waiting:
                raise Broken("not ready: " + ", ".join(waiting))
        until(ready, seconds)

    def execute(self, stack, service, *cmd):
        return self.compose(stack, "exec", "-T", service, *cmd)

    def http(self, host, path="/", data=None, headers=None):
        """Ask Traefik for an app by host name, the way the tunnel does."""
        port = self.compose("infra", "port", "traefik", "80").strip().rsplit(":", 1)[1]
        req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=data, headers={
            "Host": f"{host}.{DOMAIN}", "X-Forwarded-Proto": "https", **(headers or {})})
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect)
        try:
            with opener.open(req, timeout=20) as r:
                return r.status, r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode("utf-8", "replace")
        except OSError as e:
            return 0, repr(e)

    def expect(self, host, path, test, seconds=120, **kw):
        def ready():
            status, body = self.http(host, path, **kw)
            try:
                ok = test(status, body)
            except (ValueError, KeyError, TypeError):
                ok = False
            if not ok:
                raise Broken(f"{host}{path} answered {status}: {body[:300]}")
            return body
        return until(ready, seconds)

    def logs(self):
        for stack in self.started:
            print(f"--- last log lines, {stack} ---")
            print(self.compose(stack, "logs", "--no-color", "--tail", "40", check=False)[-12000:])

    def remove(self):
        for stack in reversed(self.started):
            self.compose(stack, "down", "-v", "--remove-orphans", "--rmi", "local", check=False)
        # Containers may have written files here as another user.
        shutil.rmtree(self.dir, ignore_errors=True)


def add_route(routes, service, labels):
    """Turn one container's Traefik labels into the same route in file form."""
    if labels.get("traefik.enable") != "true":
        return
    for key, rule in labels.items():
        m = re.fullmatch(r"traefik\.http\.routers\.([\w-]+)\.rule", key)
        if m:
            name = m[1]
            port = labels[f"traefik.http.services.{name}.loadbalancer.server.port"]
            entry = labels[f"traefik.http.routers.{name}.entrypoints"]
            routes["routers"][name] = {"rule": rule, "entryPoints": [entry], "service": name}
            routes["services"][name] = {"loadBalancer": {"servers": [{"url": f"http://{service}:{port}"}]}}


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def until(fn, seconds):
    end = time.time() + seconds
    while True:
        try:
            return fn()
        except Broken:
            if time.time() > end:
                raise
            time.sleep(2)


# --- what we rely on, per stack ----------------------------------------------

def ok(status, body):
    return status == 200


def says(key, *values):
    return lambda status, body: status == 200 and json.loads(body)[key] in values


def check_infra(s):
    s.expect("portainer", "/api/status", lambda c, b: c == 200 and json.loads(b)["Version"])
    # The tunnel config from the docs must still be valid. No account needed.
    sample = (s.root / "services/cloudflared/README.md").read_text().split("```yaml")[1].split("```")[0]
    text = re.sub(r"(?m)^   ", "", sample).replace("<tunnel-id>", str(uuid.uuid4()))
    (s.root / "services/cloudflared/config.yml").write_text(text)
    flags = s.services("infra")["cloudflared"]["command"]
    if "--no-autoupdate" not in flags:
        raise Broken("cloudflared command changed, update this check")
    s.fetch("infra", ["cloudflared"] + ([] if s.isolated else ["watchtower"]))
    s.compose("infra", "run", "--rm", "--no-deps", "cloudflared",
              "tunnel", "--no-autoupdate", "--config", "/etc/cloudflared/config.yml", "ingress", "validate")
    if s.isolated:
        print("skipped: Watchtower and Traefik's Docker discovery are only checked on a GitHub runner")
        return
    # Looks at containers in our own scope only, and there are none. Changes nothing.
    s.compose("infra", "run", "--rm", "--no-deps", "-e", "WATCHTOWER_SCHEDULE=", "watchtower",
              "--run-once", "--monitor-only", "--scope", PREFIX)


def check_databases(s):
    have = s.execute("databases", "postgres", "psql", "-U", "admin", "-Atc", "SELECT datname FROM pg_database").split()
    missing = {"n8n", "temporal", "paperless", "umami", "shlink"} - set(have)
    if missing:
        raise Broken(f"databases not created: {missing}")
    if "PONG" not in s.execute("databases", "redis", "redis-cli", "ping"):
        raise Broken("redis does not answer")
    s.execute("databases", "postgres", "psql", "-U", "admin", "-d", "n8n", "-c", "CREATE TABLE marker AS SELECT 42 AS answer")
    run("bash", str(s.root / "scripts/backup-postgres.sh"))
    dump = next((s.root / "backups").glob("n8n-*.sql.gz"))
    s.execute("databases", "postgres", "psql", "-U", "admin", "-c", "CREATE DATABASE restored")
    run("bash", "-c", 'gunzip -c "$1" | docker exec -i "$2" psql -q -v ON_ERROR_STOP=1 -U admin -d restored', "_", str(dump),
        s.compose("databases", "ps", "-q", "postgres").strip())
    if "42" not in s.execute("databases", "postgres", "psql", "-U", "admin", "-d", "restored", "-Atc", "SELECT answer FROM marker"):
        raise Broken("the backup did not restore")


def check_tools(s):
    s.expect("tools", "/", ok)
    s.expect("draw", "/", ok)
    s.expect("status", "/api/entry-page", says("type", "entryPage"))
    s.expect("pdf", "/api/v1/info/status", says("status", "UP"))
    s.expect("code", "/healthz", says("status", "alive", "expired"))
    s.execute("tools", "code-server", "sh", "-c", "touch ~/.local/share/code-server/probe ~/.config/probe")


def check_monitoring(s):
    s.expect("logs", "/healthcheck", ok)


def check_analytics(s):
    s.expect("analytics", "/api/heartbeat", ok)
    login = json.dumps({"username": "admin", "password": "umami"}).encode()
    s.expect("analytics", "/api/auth/login", lambda c, b: c == 200 and json.loads(b)["token"],
             data=login, headers={"Content-Type": "application/json"})
    s.expect("go", "/rest/health", says("status", "pass"))


def check_kimai(s):
    s.expect("timesheets", "/en/login", ok)
    # Writes to the database, so this proves Kimai and MariaDB work together.
    s.execute("kimai", "kimai", "/opt/kimai/bin/console", "kimai:user:create", "probe", "probe@example.com", "ROLE_USER", PASSWORD)


def check_workflow(s):
    # Through the UI to the server and its database.
    s.expect("temporal", "/api/v1/namespaces", lambda c, b: c == 200 and "default" in [
        n["namespaceInfo"]["name"] for n in json.loads(b)["namespaces"]])
    # The schema step runs on every `up`, so a second run has to work on a full database.
    s.compose("workflow", "run", "--rm", "--no-deps", "temporal-schema")


def check_n8n(s):
    s.expect("n8n", "/healthz/readiness", ok)
    for tool in (["git", "--version"], ["ssh", "-V"], ["rsync", "--version"], ["curl", "--version"], ["gh", "--version"]):
        s.execute("n8n", "n8n", *tool)


def check_sites(s):
    s.expect("racks", "/", ok)
    # The LPM source is not in this repo. Check only that its base image has what the command uses.
    s.compose("sites", "run", "--rm", "--no-deps", "lpm", "sh", "-c", "node --version && npm --version")


def check_knowledge(s):
    s.expect("notes", "/info", lambda c, b: c == 200 and json.loads(b)["type"] == "selfhosted", seconds=180)
    s.execute("knowledge", "affine", "test", "-s", "/root/.affine/config/private.key")
    if "vector" not in s.execute("knowledge", "affine-db", "psql", "-U", "affine", "-Atc", "SELECT extname FROM pg_extension"):
        raise Broken("AFFiNE did not install the vector extension")
    # A Word file goes through Tika (text) and Gotenberg (PDF) before Paperless files it.
    auth = {"Authorization": "Basic " + base64.b64encode(f"admin:{PASSWORD}".encode()).decode(), "Accept": "application/json"}
    s.expect("docs", "/api/documents/", ok, headers=auth, seconds=180)
    word = "marigold" + uuid.uuid4().hex[:8]
    body, kind = upload("probe.docx", docx(word))
    status, answer = s.http("docs", "/api/documents/post_document/", data=body, headers={**auth, "Content-Type": kind})
    if status != 200:
        raise Broken(f"Paperless refused the upload: {status} {answer[:300]}")
    s.expect("docs", "/api/documents/", lambda c, b: c == 200 and any(
        word in d["content"] and d["archived_file_name"] for d in json.loads(b)["results"]), headers=auth, seconds=90)


def docx(text):
    """The smallest Word file that is still valid."""
    office = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    schemas = "http://schemas.openxmlformats.org"
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.writestr("[Content_Types].xml", f'<?xml version="1.0"?><Types xmlns="{schemas}/package/2006/content-types">'
                   '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                   f'<Override PartName="/word/document.xml" ContentType="{office}.main+xml"/></Types>')
        z.writestr("_rels/.rels", f'<?xml version="1.0"?><Relationships xmlns="{schemas}/package/2006/relationships">'
                   f'<Relationship Id="r1" Type="{schemas}/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/></Relationships>')
        z.writestr("word/document.xml", f'<?xml version="1.0"?><w:document xmlns:w="{schemas}/wordprocessingml/2006/main">'
                   f"<w:body><w:p><w:r><w:t>{text}</w:t></w:r></w:p></w:body></w:document>")
    return out.getvalue()


def upload(name, data):
    mark = uuid.uuid4().hex
    head = f'--{mark}\r\nContent-Disposition: form-data; name="document"; filename="{name}"\r\nContent-Type: application/octet-stream\r\n\r\n'
    return head.encode() + data + f"\r\n--{mark}--\r\n".encode(), f"multipart/form-data; boundary={mark}"


CHECKS = {k[6:]: v for k, v in globals().items() if k.startswith("check_")}


# --- entry point --------------------------------------------------------------

def check(stack, versions=None):
    """Returns (WORKS, BROKEN or UNKNOWN, reason)."""
    versions = versions or {}
    unknown = set(versions) - {d["name"] for d in DEPS}
    if unknown:
        raise SystemExit(f"not in tests/deps.json: {unknown}")
    if run("docker", "ps", "-aq", "--filter", f"name={PREFIX}-").strip():
        raise SystemExit(f"containers named {PREFIX}-* already exist; is another check running?")
    s = Stack(stack, versions)
    try:
        # cloudflared needs a real account, and watchtower would act on this machine.
        s.up("infra", "traefik", *(["portainer"] if stack == "infra" else []))
        for other in NEEDS.get(stack, []):
            s.up(other)
        if stack not in ("infra", "sites"):
            s.up(stack)
        elif stack == "sites":
            s.up("sites", "rackula")
            s.fetch("sites", ["lpm"])
        CHECKS[stack](s)
        return WORKS, "works"
    except CannotTell as e:
        return UNKNOWN, str(e)
    except (Broken, subprocess.TimeoutExpired) as e:
        s.logs()
        return BROKEN, str(e)
    finally:
        s.remove()


def main(argv):
    if not argv or argv[0] not in CHECKS:
        raise SystemExit(f"{__doc__}\nStacks: {', '.join(sorted(CHECKS))}")
    code, reason = check(argv[0], dict(a.split("=", 1) for a in argv[1:]))
    print({WORKS: "WORKS", BROKEN: "BROKEN", UNKNOWN: "COULD NOT TELL"}[code] + f": {argv[0]}: {reason}")
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
