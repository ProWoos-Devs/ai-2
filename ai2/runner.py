"""Starting and reaching the on-demand llama-server, and the model catalog
entries the commands share.

`ai-2 chat`, `ai-2 doc` and `ai-2 knowledge` all need the same few things: is
a server answering on that port, start one and wait for it, which catalog
entry is this id, download this model. They lived in cli.py, which meant that
splitting the knowledge commands out of it would have made that module import
cli, and `python -m ai2.cli` (which is how a server is started) would then
execute cli twice. They belong to neither command area, so they are here.
"""

from __future__ import annotations

import os
import sys

from . import serverstate
from .models import load_catalog
from . import runtime
from .runtime import download_model, download_preflight, model_dir


SPEECH_PREFIX = "whisper-"


def _speech_entries() -> list[dict]:
    """The speech models as `ai-2 model` sees them: the same files, ids
    prefixed so nothing confuses one with a chat model. The two catalogs stay
    separate on purpose (everything that reads models.yml treats an entry as
    a chat model), but the files are 44 to 265 MB in the same directory and
    `ai-2 model list|rm|verify` could not see them at all."""
    from . import speech
    return [dict(m, id=SPEECH_PREFIX + m["id"], kind="speech") for m in speech.load_catalog()]


def _catalog_entry(model_id: str) -> dict | None:
    """Any catalog entry by id, embedders and speech models included (pull, rm
    and verify take them; serve and chat check the kind themselves). A speech
    model answers to `whisper-base` and to the bare `base` that
    `ai-2 transcribe --model` uses."""
    found = next((m for m in load_catalog(kind=None) if m["id"] == model_id), None)
    if found is not None:
        return found
    wanted = model_id if model_id.startswith(SPEECH_PREFIX) else SPEECH_PREFIX + model_id
    return next((m for m in _speech_entries() if m["id"] == wanted), None)


def _pull_model(model: dict, force: bool = False) -> int:
    existing = runtime.find_model_file(model["file"])
    if existing:
        print(f"{model['label']} already present at {existing}")
        return 0
    dest = model_dir()
    problem = download_preflight(model, dest)
    if problem and not force:
        print(f"error: {problem}. Free some space, or pass --force to try anyway.", file=sys.stderr)
        return 1
    print(f"Downloading {model['label']} ({model['file_mb']} MB) to {dest}/ ...")

    def progress(done, total):
        pct = f"{done * 100 // total:3d}%" if total else ""
        print(f"\r  {done // (1 << 20):5d} MB {pct}", end="", flush=True)

    try:
        path = download_model(model, dest, progress=progress)
    except Exception as exc:
        print(f"\nerror: download failed: {exc}", file=sys.stderr)
        return 1
    print(f"\nSaved {path}")
    return 0


def EMBED_IDLE_OR(defaults: dict) -> int:
    """The embedding server's idle timeout: the tier's, capped at doc.EMBED_IDLE_S,
    and never 'keep running' (0)."""
    from . import doc as docmod
    tier_idle = defaults.get("idle_timeout_s") or 0
    return min(tier_idle, docmod.EMBED_IDLE_S) if tier_idle else docmod.EMBED_IDLE_S


def _server_ready(url: str, timeout: float = 2.0) -> bool:
    """True only when llama-server reports status "ok". It answers /health
    with 200 while the model is still loading (found on the 2011 laptop:
    requests then get 503 "Loading model"), so the body must be checked."""
    import urllib.request
    try:
        with urllib.request.urlopen(url.rstrip("/") + "/health", timeout=timeout) as r:
            if r.status != 200:
                return False
            body = r.read(2000).decode("utf-8", "replace")
            return '"ok"' in body
    except Exception:
        return False


def _server_model_file(url: str, timeout: float = 5.0) -> str | None:
    """The file name of the model this endpoint has loaded, or None if it cannot
    say. llama-server gives the path in /v1/models, and answers at once even
    in the middle of a long batch, when /slots times out (measured on b10398,
    2026-11-02). No key is sent: up to b10398 a server started with an API
    key still answered /v1/models without it, from b12359 (b12774 too) it answers 401 and
    this returns None. Either way such a server refuses AI-2's own requests,
    which carry no key either (embeddings and /slots answered 401 on both,
    2026-11-25), so the only change is where it fails."""
    import json
    import urllib.request
    try:
        with urllib.request.urlopen(url.rstrip("/") + "/v1/models", timeout=timeout) as r:
            data = json.loads(r.read(200000).decode("utf-8", "replace"))
        model_id = data["data"][0]["id"]
    except Exception:
        return None
    return os.path.basename(model_id) if isinstance(model_id, str) and model_id else None


def _port_owners(port: int, proc_net: str = "/proc/net") -> set[int]:
    """The accounts listening on this port. Empty when the kernel's tables cannot
    be read, which rules nobody out."""
    owners = set()
    for table in ("tcp", "tcp6"):
        try:
            with open(os.path.join(proc_net, table)) as fh:
                rows = fh.readlines()[1:]
        except OSError:
            continue
        for row in rows:
            cols = row.split()
            if len(cols) > 7 and cols[3] == "0A" and int(cols[1].rsplit(":", 1)[1], 16) == port:
                owners.add(int(cols[7]))
    return owners


def endpoint_problem(url: str, port: int, expected_file: str | None = None) -> str | None:
    """Why this healthy endpoint must not be used, or None. A healthy answer says
    nothing about who is answering: on a computer several people share, the port
    can be another account's, and what is sent there is theirs to read. And an
    index embedded with the wrong model is wrong without any error."""
    others = _port_owners(port) - {os.getuid()}
    if others:
        return (f"port {port} belongs to another account on this computer, so AI-2 will not send "
                "anything there. That server has to stop first.")
    running_file = _server_model_file(url)
    if running_file is None:
        return (f"something answers on port {port} but does not say which model it runs, so AI-2 "
                "will not use it. Stop that program first.")
    if expected_file and running_file != expected_file:
        return (f"the server on port {port} is running {running_file}, not {expected_file}. "
                "Stop it first:  ai-2 stop  (if AI-2 started it)")
    return None


def _ensure_server(hw, model: dict, port: int, record: str, wait: int = 180,
                   idle_timeout: int | None = None) -> str | None:
    """The base URL of a running `ai-2 serve` for `model` on `port`: start it
    detached when nothing answers there (the same way `ai-2 chat` does), wait
    until it reports ready. An endpoint that answers is used only once it has
    shown it runs this model, under this account (endpoint_problem). None, with
    the reason printed, when it cannot."""
    url = f"http://127.0.0.1:{port}/"
    running = serverstate.read_server(record)
    if running and running.get("model") and running["model"] != model["id"]:
        print(f"error: a server is already running with {running['model']}, not {model['id']}. "
              f"Stop it first:  ai-2 stop", file=sys.stderr)
        return None
    if not _server_ready(url):
        with serverstate.start_lock(record):
            if not _server_ready(url) and not _start_server(hw, model, port, record, url, wait, idle_timeout):
                return None
    problem = endpoint_problem(url, port, model["file"])
    if problem:
        print(f"error: {problem}", file=sys.stderr)
        return None
    return url


def _start_server(hw, model: dict, port: int, record: str, url: str, wait: int,
                  idle_timeout: int | None) -> bool:
    """Start `ai-2 serve` detached and wait until it reports ready. False, with
    the reason printed, when it cannot."""
    import subprocess
    if runtime.find_runtime(hw.cpu_variant) is None or runtime.find_model_file(model["file"]) is None:
        print("AI-2 is not set up on this computer yet. Run:  ai-2 wizard", file=sys.stderr)
        return False
    state_dir = serverstate.state_dir()
    os.makedirs(state_dir, exist_ok=True)
    log = open(serverstate.log_file(record), "ab")
    cmd = [sys.executable, "-m", "ai2.cli", "serve", "--port", str(port), "--model", model["id"]]
    if idle_timeout is not None:
        cmd += ["--idle-timeout", str(idle_timeout)]
    child = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True,
                             cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    print(f"Starting {model['label']} ... this takes a moment on a slow disk", flush=True)
    return wait_until_ready(child, url, wait, serverstate.log_file(record))


def wait_until_ready(child, url: str, wait: int, log_path: str) -> bool:
    """Wait for the `ai-2 serve` just started to report ready. False, with the
    reason printed, when it does not: at once when the child has ended (a model
    file that cannot be loaded ends it within a second, and waiting out the
    whole time would hold a chat for minutes), otherwise after `wait` seconds,
    which stay long because a live child may be reading a model off a slow disk."""
    import time
    start = time.monotonic()
    last_note = start
    pause = 0.1                    # soon at first: a small model is ready quickly
    while time.monotonic() < start + wait and not _server_ready(url):
        if child.poll() is not None:
            break
        time.sleep(pause)
        pause = min(pause * 1.5, 1.0)
        if time.monotonic() - last_note >= 10:
            last_note = time.monotonic()
            print(f"  still starting ({int(last_note - start)} s)", flush=True)
    if _server_ready(url):         # also when the child ended because another one is serving
        return True
    if child.poll() is not None:
        print(f"error: the server stopped while starting (see {log_path})", file=sys.stderr)
    else:
        print(f"error: the server did not come up within {wait} s (see {log_path})", file=sys.stderr)
    return False
