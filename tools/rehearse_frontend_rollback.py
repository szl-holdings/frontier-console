"""Rehearse a frontend or paired app and frontend rollback of this console on one loopback origin."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import threading
import time
from tempfile import TemporaryDirectory

if __package__:
    from .review_contract import projection
    from .runtime_smoke import check, data_for, get
else:
    from review_contract import projection
    from runtime_smoke import check, data_for, get


ROOT = Path(__file__).resolve().parents[1]
RUNTIME_FILES = ("Dockerfile", "requirements.lock", "requirements.txt", "app.py")


def source_files(revision):
    if not re.fullmatch("[0-9a-f]{40}", revision):
        raise ValueError("provide a full, immutable Git commit SHA")

    def git(*args):
        return subprocess.check_output(["git", *args], cwd=ROOT)

    if git("rev-parse", "--verify", revision + "^{commit}").decode().strip() != revision:
        raise ValueError("revision does not name a local commit")
    static_tree = git("ls-tree", "-rz", "--name-only", revision, "--", "static")
    paths = list(RUNTIME_FILES) + [item.decode() for item in static_tree.split(b"\0") if item]
    return {path: git("show", revision + ":" + path) for path in paths}


def digest(content):
    return hashlib.sha256(content).hexdigest()


def expected_review(files):
    if "static/public-review.json" not in files:
        return None
    report = projection(files["static/public-review.json"])
    return digest(json.dumps(report, sort_keys=True).encode())


def probe_phase(port, app_hash, html_hash, wrong_html, review_hash, wrong_app):
    import uvicorn

    # Load the staged app in this fresh, credential-free interpreter.
    sys.path.insert(0, os.getcwd())
    server = uvicorn.Server(uvicorn.Config("app:app", log_level="warning"))
    with socket.socket() as listener:
        if os.name == "nt":
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        else:
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(("127.0.0.1", port))
        port = listener.getsockname()[1]
        worker = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        worker.start()
        try:
            deadline = time.monotonic() + 15
            while not server.started:
                if not worker.is_alive() or time.monotonic() >= deadline:
                    raise RuntimeError("isolated app did not start")
                time.sleep(0.05)
            result = check(port, app_hash, html_hash, review_hash)
            if data_for(get(port, "/healthz")).get("self_sha256") != app_hash:
                raise ValueError("liveness route reported a different app")
            controls = [("HTML", app_hash, wrong_html)]
            if wrong_app is not None:
                controls.append(("app", wrong_app, html_hash))
            for name, app, html in controls:
                try:
                    check(port, app, html, review_hash)
                except ValueError as exc:
                    if str(exc) != f"served {name} does not match GitHub checkout":
                        raise
                else:
                    raise ValueError(f"wrong {name} was accepted")
                result[f"opposite_{name.lower()}_expectation"] = "REJECTED"
            return {"port": port, **result, "healthz": "PASS"}
        finally:
            server.should_exit = True
            worker.join(timeout=10)
            if worker.is_alive():
                raise RuntimeError("owned server did not stop")


def measure(directory, port, files, wrong_html, wrong_app=None):
    for path, content in files.items():
        target = directory / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
    environment = {key: os.environ[key] for key in ("PATH", "SystemRoot", "TEMP", "TMP", "TMPDIR")
                   if key in os.environ}
    environment["PYTHONDONTWRITEBYTECODE"] = "1"
    command = [sys.executable, str(Path(__file__).resolve()), "--phase"]
    expected = [port, digest(files["app.py"]), digest(files["static/index.html"]), wrong_html,
                expected_review(files), wrong_app]
    raw = subprocess.check_output(command, input=json.dumps(expected).encode(), cwd=directory,
                                  env=environment, timeout=45)
    return json.loads(raw)


def rehearse(previous, candidate, *, with_app=False):
    before, after = source_files(previous), source_files(candidate)
    diff = {path for path in before.keys() | after.keys() if before.get(path) != after.get(path)}
    if with_app:
        if diff != {"static/index.html", "app.py"} or "static/public-review.json" not in before:
            raise ValueError("paired rehearsal requires only app.py and static/index.html changes and a fixed review")
    elif diff != {"static/index.html"}:
        raise ValueError("this rehearsal requires an isolated static/index.html change")
    port = 0
    phases = []
    with TemporaryDirectory(prefix="frontier-rollback-") as scratch:
        for name, rev, files, opposite in (("baseline", previous, before, after),
                                           ("candidate", candidate, after, before),
                                           ("restored", previous, before, after)):
            wrong_app = digest(opposite["app.py"]) if with_app else None
            result = measure(Path(scratch), port, files, digest(opposite["static/index.html"]), wrong_app)
            port = result.pop("port")
            phases.append({"phase": name, "revision": rev, **result})
    return {"scope": "loopback source rollback", "phases": phases,
            "with_app": with_app,
            "locked_inputs_sha256": {p: digest(before[p]) for p in sorted(before.keys() - diff)},
            "production_admission": "NOT_EVALUATED"}


if __name__ == "__main__":
    if sys.argv[1:] == ["--phase"]:
        print(json.dumps(probe_phase(*json.load(sys.stdin))))
        sys.exit(0)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("previous", help="full SHA of the previous source revision")
    parser.add_argument("candidate", help="full SHA of the reviewed candidate revision")
    parser.add_argument("--with-app", action="store_true", help="require a paired app and HTML change")
    args = parser.parse_args()
    print(json.dumps(rehearse(args.previous, args.candidate, with_app=args.with_app),
                     sort_keys=True, indent=2))
