#!/usr/bin/env python3
"""Look for new versions, try them, and keep one open report for each.

    python3 tests/watch.py find                    list what is new, as JSON
    python3 tests/watch.py try <name> <version>    test it, write report.json
    python3 tests/watch.py report <report.json>    open or update the GitHub issue

`try` has three outcomes, and they are never mixed:
  update        the new version passed
  break         the new version failed twice and the pinned one passed, same run
  inconclusive  a download failed, or the pinned version failed too
"""
import json
import os
import re
import subprocess
import sys
import urllib.request
from concurrent.futures import ThreadPoolExecutor

import stackcheck
from stackcheck import BROKEN, DEPS, UNKNOWN, WORKS

MANIFESTS = ", ".join([
    "application/vnd.oci.image.index.v1+json", "application/vnd.docker.distribution.manifest.list.v2+json",
    "application/vnd.oci.image.manifest.v1+json", "application/vnd.docker.distribution.manifest.v2+json"])


class Registry:
    def __init__(self, image):
        if image.startswith("ghcr.io/"):
            self.name = image[len("ghcr.io/"):]
            self.host, auth = "ghcr.io", "https://ghcr.io/token?"
        else:
            self.name = image if "/" in image else "library/" + image
            self.host, auth = "registry-1.docker.io", "https://auth.docker.io/token?service=registry.docker.io&"
        with urllib.request.urlopen(f"{auth}scope=repository:{self.name}:pull", timeout=30) as r:
            self.token = json.load(r)["token"]

    def open(self, url, method="GET"):
        return urllib.request.urlopen(urllib.request.Request(url, method=method, headers={
            "Authorization": "Bearer " + self.token, "Accept": MANIFESTS}), timeout=30)

    def tags(self):
        url, tags = f"https://{self.host}/v2/{self.name}/tags/list?n=1000", []
        while url:
            with self.open(url) as r:
                tags += json.load(r)["tags"] or []
                more = re.search(r'<([^>]+)>; rel="next"', r.headers.get("Link") or "")
            url = more and f"https://{self.host}{more[1]}"
        return tags

    def digest(self, tag):
        with self.open(f"https://{self.host}/v2/{self.name}/manifests/{tag}", "HEAD") as r:
            return r.headers["Docker-Content-Digest"]


def order(version):
    return [int(n) for n in re.findall(r"\d+", version)]


def newest(dep, current, tags, digest):
    """The version to move to, or None.

    With a channel (a moving tag such as `stable`) only the version the project
    itself points that channel at counts, so pre-releases are left alone.
    """
    if "tag" not in dep:  # no version tags at all: compare the image itself
        latest = f"{dep['channel']}@{digest(dep['channel'])}"
        return latest if latest != current else None
    newer = sorted((t for t in tags if re.fullmatch(dep["tag"], t) and order(t) > order(current)), key=order, reverse=True)
    if "channel" not in dep:
        return newer[0] if newer else None
    if not newer:
        return None
    target = digest(dep["channel"])
    return next((t for t in newer[:40] if digest(t) == target), None)


def find_one(dep):
    current = stackcheck.pinned(dep)
    if "github" in dep:
        refs = subprocess.run(["git", "ls-remote", "--tags", "--refs", f"https://github.com/{dep['github']}"],
                              check=True, capture_output=True, text=True, timeout=60).stdout
        latest = max(re.findall(r"refs/tags/v(\d+\.\d+\.\d+)$", refs, re.M), key=order)
        new = latest if order(latest) > order(current) else None
    else:
        registries = [Registry(i) for i in dep["images"]]
        new = newest(dep, current, registries[0].tags() if "tag" in dep else [], registries[0].digest)
        # Images that move together have to all have the new version.
        if new and len(registries) > 1:
            new = new if all(new in r.tags() for r in registries[1:]) else None
    return new and {"name": dep["name"], "stack": dep["stack"], "current": current, "new": new}


def find():
    def safe(dep):
        try:
            return find_one(dep)
        except (OSError, subprocess.SubprocessError) as e:  # says nothing about the dependency
            print(f"::warning::could not look up {dep['name']}: {e}", file=sys.stderr)
    with ThreadPoolExecutor(4) as pool:
        return [r for r in pool.map(safe, DEPS) if r]


def decide(pinned, tries):
    """The outcome, from the result of the pinned version and of the tries of the new one."""
    if pinned != WORKS:
        return "inconclusive"
    if WORKS in tries:
        return "update"
    return "break" if tries and all(t == BROKEN for t in tries) else "inconclusive"


def try_version(name, version):
    dep = next(d for d in DEPS if d["name"] == name)
    current = stackcheck.pinned(dep)
    pinned, reason = stackcheck.check(dep["stack"])
    tries = []
    while pinned == WORKS and len(tries) < 2 and WORKS not in tries:
        result, reason = stackcheck.check(dep["stack"], {name: version})
        tries.append(result)
        if result == UNKNOWN:
            break
    return {"name": name, "stack": dep["stack"], "current": current, "new": version,
            "outcome": decide(pinned, tries), "pinned": pinned, "tries": tries, "reason": reason[-3000:]}


def short(version):
    return re.sub(r"(@sha256:\w{12})\w+", r"\1", version)


def title(r):
    return f"{r['name']} {short(r['new'])}"


def text(r):
    move = f"`{short(r['current'])}` to `{short(r['new'])}`"
    again = f"\n\nTo repeat this on your machine:\n\n```\npython3 tests/stackcheck.py {r['stack']} {r['name']}={r['new']}\n```"
    if r["outcome"] == "update":
        return f"{r['name']} can move from {move}. The `{r['stack']}` checks pass with the new version. The checks start with empty data, so read the release notes and back up before updating.{again}"
    return (f"{r['name']} {move} breaks the `{r['stack']}` stack. The pinned version passed in the same run and the new one failed twice. "
            f"Stay on the pinned version until this is solved.\n\n```\n{r['reason']}\n```{again}")


def gh(*args):
    return subprocess.run(["gh", *args], check=True, capture_output=True, text=True).stdout


def report(r):
    if r["outcome"] == "inconclusive":
        print(f"{title(r)}: inconclusive, nothing reported. {r['reason']}")
        return
    label = "dependency-break" if r["outcome"] == "break" else "dependency-update"
    color = "b60205" if r["outcome"] == "break" else "0e8a16"
    gh("label", "create", label, "--color", color, "--force")
    issues = [i for l in ("dependency-break", "dependency-update") for i in json.loads(
        gh("issue", "list", "--label", l, "--state", "all", "--limit", "500", "--json", "number,title,state,labels"))]
    same = [i for i in issues if i["title"] == title(r)]
    if same:
        # Already reported. Speak up again only if the outcome changed while it was open.
        if same[0]["state"] == "OPEN" and label not in [l["name"] for l in same[0]["labels"]]:
            number = str(same[0]["number"])
            other = {"dependency-break", "dependency-update"} - {label}
            gh("issue", "edit", number, "--body", text(r), "--add-label", label, "--remove-label", other.pop())
            gh("issue", "comment", number, "--body", f"Tried again: the outcome is now `{r['outcome']}`.")
        return
    url = gh("issue", "create", "--title", title(r), "--label", label, "--body", text(r)).strip()
    for old in issues:
        if old["state"] == "OPEN" and old["title"].rsplit(" ", 1)[0] == r["name"]:
            gh("issue", "close", str(old["number"]), "--comment", f"Replaced by {url}")


def main(argv):
    if argv[:1] == ["find"]:
        print(json.dumps(find()))
    elif argv[:1] == ["try"] and len(argv) == 3:
        result = try_version(*argv[1:])
        with open("report.json", "w") as f:
            json.dump(result, f, indent=2)
        print(f"{title(result)}: {result['outcome']}")
        if os.environ.get("GITHUB_STEP_SUMMARY"):
            with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as f:
                f.write(f"{title(result)}: **{result['outcome']}**\n")
    elif argv[:1] == ["report"] and len(argv) == 2:
        with open(argv[1]) as f:
            report(json.load(f))
    else:
        raise SystemExit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
