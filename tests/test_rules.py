"""Fast checks. No containers and no network. Needs the `docker compose` command.

    python3 -m unittest discover tests
"""
import json
import os
import re
import shutil
import unittest
from unittest import mock

import selftest
import stackcheck
import watch
from stackcheck import BROKEN, DEPS, ROOT, UNKNOWN, WORKS

ALPINE = "alpine"  # not watched: it follows the Alpine release inside the n8n image
FLOATING = re.compile(r"(latest|stable|main|edge|lts|\d+|\d+-\w+)$")


def images():
    for path in stackcheck.version_files(ROOT):
        for ref in re.findall(r"(?m)^\s*(?:image:|FROM)\s+(\S+)", path.read_text()):
            yield path.relative_to(ROOT), ref


def split(ref):
    name = ref.split("@")[0]
    image, _, tag = name.partition(":")
    return image, tag


class Pins(unittest.TestCase):
    def test_every_image_has_an_exact_version(self):
        loose = [f"{p}: {r}" for p, r in images()
                 if "@sha256:" not in r and split(r)[0] != ALPINE and (not split(r)[1] or FLOATING.match(split(r)[1]))]
        self.assertEqual(loose, [])

    def test_every_image_is_watched_and_nothing_else_is(self):
        used = {split(r)[0] for _, r in images()} - {ALPINE}
        self.assertEqual(used, {i for d in DEPS for i in d.get("images", [])})

    def test_every_pin_fits_its_watch_rule(self):
        for dep in DEPS:
            with self.subTest(dep["name"]):
                version = stackcheck.pinned(dep)  # fails if two files disagree
                if "tag" in dep:
                    self.assertRegex(version, f"^(?:{dep['tag']})$")

    def test_every_stack_has_a_check(self):
        self.assertEqual({p.name for p in (ROOT / "stacks").iterdir() if p.is_dir()}, set(stackcheck.CHECKS))
        self.assertLessEqual({d["stack"] for d in DEPS}, set(stackcheck.CHECKS))

    def test_everything_comes_back_after_docker_restarts(self):
        """With unless-stopped, a container Docker recorded as stopped stays down."""
        wrong = [f"{p.relative_to(ROOT)}: {policy}" for p in ROOT.glob("stacks/*/docker-compose.yml")
                 for policy in re.findall(r"(?m)^    restart: (.+)$", p.read_text()) if policy != "always"]
        self.assertEqual(wrong, [])

    def test_every_setting_is_in_the_example_file(self):
        known = set(re.findall(r"(?m)^(\w+)=", (ROOT / ".env.example").read_text()))
        used = {v for p in ROOT.glob("stacks/*/docker-compose.yml")
                for line in p.read_text().splitlines() if not line.lstrip().startswith("#")
                for v in re.findall(r"(?<!\$)\$\{(\w+)", line)}
        self.assertEqual(used - known, set())


class Isolation(unittest.TestCase):
    """What a check would start, read from the rendered compose config."""

    def copy(self, name, env):
        with mock.patch.dict(os.environ, env, clear=False):
            if not env:
                os.environ.pop("GITHUB_ACTIONS", None)
            s = stackcheck.Stack(name, {})
        self.addCleanup(shutil.rmtree, s.dir, ignore_errors=True)
        return s

    def stacks(self, s):
        for path in sorted((s.root / "stacks").iterdir()):
            yield path.name, s.compose(path.name, "config", "--format", "json")

    def test_nothing_outside_the_copy_can_react_to_it(self):
        s = self.copy("infra", {})
        ignore = {"traefik.enable": "false", "com.centurylinklabs.watchtower.enable": "false"}
        for stack, text in self.stacks(s):
            config = json.loads(text)
            for name, service in config["services"].items():
                with self.subTest(f"{stack}/{name}"):
                    self.assertEqual(service.get("labels"), ignore)
                    self.assertNotIn("container_name", service)
                    self.assertNotIn("network_mode", service)
                    ports = service.get("ports", [])
                    if name == "traefik":
                        self.assertEqual([(p.get("host_ip"), p.get("published"), p["target"]) for p in ports],
                                         [("127.0.0.1", None, 80)])
                        self.assertNotIn("docker.sock", json.dumps(service))
                        self.assertNotIn("providers.docker", json.dumps(service["command"]))
                    else:
                        self.assertEqual(ports, [])
            for kind in ("networks", "volumes"):
                for item in config.get(kind, {}).values():
                    self.assertTrue(item["name"].startswith(stackcheck.PREFIX), f"{stack}: {item['name']}")

    def test_every_route_moves_to_the_file(self):
        s = self.copy("infra", {})
        hosts = {h for p in ROOT.glob("stacks/*/docker-compose.yml")
                 for h in re.findall(r"rule=Host\(`([\w-]+)\.", p.read_text())}
        routes = json.loads((s.root / "routes.yml").read_text())["http"]
        self.assertEqual({r["rule"] for r in routes["routers"].values()},
                         {f"Host(`{h}.{stackcheck.DOMAIN}`)" for h in hosts})
        self.assertEqual(routes["services"]["kimai"]["loadBalancer"]["servers"], [{"url": "http://kimai:8001"}])

    def test_only_the_infra_check_on_a_runner_uses_docker_discovery(self):
        runner = {"GITHUB_ACTIONS": "true"}
        s = self.copy("infra", runner)
        services = s.services("infra")
        self.assertEqual(services["portainer"]["labels"]["traefik.enable"], "true")
        self.assertIn("--providers.docker=true", services["traefik"]["command"])
        self.assertTrue(self.copy("databases", runner).isolated)


class DownloadFailures(unittest.TestCase):
    def test_build_errors(self):
        for line in ["wget: server returned error: HTTP/1.1 503", "wget: bad address 'github.com'",
                     "WARNING: fetching APKINDEX: temporary error (try again later)"]:
            self.assertRegex(line, stackcheck.NETWORK)
        for line in ["wget: server returned error: HTTP/1.1 404 Not Found", "/bin/sh: apk: not found", "sha256sum: WARNING: 1 computed checksums did NOT match"]:
            self.assertNotRegex(line, stackcheck.NETWORK)


class SelfTest(unittest.TestCase):
    def test_verdicts(self):
        for case, outcome, pinned, tries, want in [
            ("passes", "update", WORKS, [WORKS], "proved"),
            ("passes", "break", WORKS, [BROKEN, BROKEN], "failed"),
            ("passes", "inconclusive", UNKNOWN, [], "unproven"),
            ("passes", "inconclusive", WORKS, [UNKNOWN], "unproven"),
            ("breaks", "break", WORKS, [BROKEN, BROKEN], "proved"),
            ("breaks", "update", WORKS, [WORKS], "failed"),
            ("breaks", "inconclusive", WORKS, [BROKEN, UNKNOWN], "unproven"),
            ("breaks", "inconclusive", BROKEN, [], "failed"),
            ("inconclusive", "inconclusive", WORKS, [UNKNOWN], "proved"),
            ("inconclusive", "break", WORKS, [BROKEN, BROKEN], "failed"),
            ("inconclusive", "inconclusive", UNKNOWN, [], "unproven"),
        ]:
            with self.subTest(case=case, outcome=outcome, pinned=pinned, tries=tries):
                self.assertEqual(selftest.judge(case, {"outcome": outcome, "pinned": pinned, "tries": tries}), want)


class NewestVersion(unittest.TestCase):
    dep = {"name": "x", "tag": r"\d+\.\d+\.\d+", "channel": "stable"}

    def pick(self, current, tags, digests, dep=None):
        return watch.newest(dep or self.dep, current, tags, digests.__getitem__)

    def test_nothing_new(self):
        self.assertIsNone(self.pick("2.0.0", ["1.9.0", "2.0.0", "latest"], {"stable": "a"}))

    def test_follows_the_channel_not_the_highest_number(self):
        digests = {"stable": "b", "2.1.0": "b", "3.0.0": "pre-release"}
        self.assertEqual(self.pick("2.0.0", ["2.0.0", "2.1.0", "3.0.0"], digests), "2.1.0")

    def test_numbers_are_compared_as_numbers(self):
        self.assertEqual(self.pick("2.9.0", ["2.9.0", "2.10.0"], {"stable": "a", "2.10.0": "a"}), "2.10.0")

    def test_other_tag_shapes_are_ignored(self):
        self.assertIsNone(self.pick("2.0.0", ["2.1.0-beta.1", "nightly-3.0.0"], {"stable": "a"}))

    def test_held_major(self):
        dep = {"name": "tika", "tag": r"3\.\d+\.\d+\.\d+"}
        self.assertIsNone(self.pick("3.4.0.0", ["3.4.0.0", "4.3.0", "4.0.0.0"], {}, dep))

    def test_image_without_versions(self):
        dep = {"name": "x", "channel": "latest"}
        self.assertIsNone(self.pick("latest@sha256:1", [], {"latest": "sha256:1"}, dep))
        self.assertEqual(self.pick("latest@sha256:1", [], {"latest": "sha256:2"}, dep), "latest@sha256:2")


class Outcomes(unittest.TestCase):
    def test_outcomes(self):
        for pinned, tries, want in [
            (WORKS, [WORKS], "update"),
            (WORKS, [BROKEN, WORKS], "update"),
            (WORKS, [BROKEN, BROKEN], "break"),
            (WORKS, [BROKEN, UNKNOWN], "inconclusive"),
            (WORKS, [UNKNOWN], "inconclusive"),
            (BROKEN, [], "inconclusive"),
            (UNKNOWN, [], "inconclusive"),
        ]:
            with self.subTest(pinned=pinned, tries=tries):
                self.assertEqual(watch.decide(pinned, tries), want)

    def result(self, **kw):
        return {"name": "tika", "stack": "knowledge", "current": "3.4.0.0", "new": "3.5.0.0", "outcome": "update", "reason": "", **kw}

    def reported(self, result, existing):
        calls = []

        def gh(*args):
            calls.append(args[:2])
            return json.dumps(existing.pop(0)) if args[:2] == ("issue", "list") else "https://example.com/9"
        with mock.patch.object(watch, "gh", gh):
            watch.report(result)
        return [c for c in calls if c not in (("label", "create"), ("issue", "list"))]

    def issue(self, title, state="OPEN", label="dependency-update"):
        return {"number": 1, "title": title, "state": state, "labels": [{"name": label}]}

    def test_one_report_per_version(self):
        self.assertEqual(self.reported(self.result(), [[], []]), [("issue", "create")])
        self.assertEqual(self.reported(self.result(), [[], [self.issue("tika 3.5.0.0")]]), [])
        self.assertEqual(self.reported(self.result(), [[], [self.issue("tika 3.5.0.0", "CLOSED")]]), [])

    def test_newer_version_replaces_the_open_report(self):
        self.assertEqual(self.reported(self.result(), [[], [self.issue("tika 3.4.1.0")]]), [("issue", "create"), ("issue", "close")])
        self.assertEqual(self.reported(self.result(), [[], [self.issue("tika-other 3.4.1.0")]]), [("issue", "create")])

    def test_inconclusive_is_silent(self):
        self.assertEqual(self.reported(self.result(outcome="inconclusive"), []), [])


if __name__ == "__main__":
    unittest.main()
