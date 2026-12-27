from __future__ import annotations

import argparse
import json
import os
import sys
import time
from dataclasses import asdict

from . import __version__, branding, gopher, persona, remote
from .i18n import LANGUAGE_INFO, tr
from .backends import get_package_backend, get_service_backend
from .benchmark import STAR_LABELS, measure
from .detect import detect
from .models import benchmark_model, is_starter, load_catalog, recommend
from . import runner, serverstate
from .knowledgecli import cmd_doc, cmd_knowledge, _ensure_embed, _loaded_embedders, _mention_knowledge_packs
from . import runtime
from .runtime import (download_model, download_preflight, find_benchmark_model, installed_models,
                      model_dir, run_llama_bench, runtime_package, sampling_args, serve,
                      serve_preflight, verify_model)
from .state import load_score, write_score
from .tiers import assign, installed_tier_id, load_tiers, resolve_config, runtime_defaults
from .tuning import apply_plan, build_plan, render_plan, revert

SCORE_PATH = "/etc/ai2/score.json"   # system location; see state.py for the user fallback


def cmd_logo(args) -> int:
    print(branding.full())
    return 0


def cmd_about(args) -> int:
    """About AI-2. --window is the menu entry: a small terminal window that
    runs this command again with --wait, which keeps it open until Enter."""
    from . import about
    if args.window:
        if about.open_window():
            return 0
        print("No terminal program found to open the About window; showing it here.", file=sys.stderr)
    print(branding.compact())
    print()
    print(about.render(about.about_lines()))
    if args.wait:
        print()
        about.wait_for_enter()
    return 0


def cmd_detect(args) -> int:
    hw = detect()
    if args.json:
        print(json.dumps(asdict(hw) | {"cpu_variant": hw.cpu_variant}, default=list, indent=2))
        return 0
    print(branding.compact())
    print()
    print(f"CPU      {hw.cpu_model}")
    print(f"         {hw.logical_cores} logical cores, "
          f"{', '.join(sorted(hw.flags)) or 'no SIMD flags detected'} ({hw.cpu_variant} build)")
    print(f"RAM      {hw.ram_nominal_gib} GB installed ({hw.ram_mib} MiB usable)")
    if hw.gpus:
        for gpu in hw.gpus:
            vram = f", {gpu.vram_mb} MB VRAM" if gpu.vram_mb else ""
            print(f"GPU      {gpu.name}{vram} (not used by the AI engine, which runs on the CPU)")
    else:
        print("GPU      none detected")
    if hw.root_disk_rotational is not None:
        print(f"Disk     {'spinning (HDD)' if hw.root_disk_rotational else 'solid state'}")
    print(f"Init     {hw.init_system}")
    return 0


def cmd_tier(args) -> int:
    hw = detect()
    tiers = load_tiers()
    tier = assign(hw, tiers)
    print(f"Tier     {tier.label}")
    print(f"Why      {hw.ram_nominal_gib} GB RAM and {hw.logical_cores} cores "
          f"meet the {tier.label} floor ({tier.ram_gib} GB, {tier.cores} cores)")
    if hw.ram_nominal_gib < min(t.ram_gib for t in tiers.values()):
        print("Note     below the Tiny floor; AI-2 will still configure the best "
              "possible experience, with remote inference as the main path")
    config = resolve_config(tier, tiers)
    caps = config.get("capabilities") or {}
    if caps:
        good = [k.replace("_", " ") for k, v in caps.items() if v in ("full", "basic", True)]
        out = [k.replace("_", " ") for k, v in caps.items() if v in ("none", False)]
        if good:
            print(f"Good for       {', '.join(good)}")
        if out:
            print(f"Not this tier  {', '.join(out)}")
    return 0


def cmd_profile(args) -> int:
    """One view of everything AI-2 knows about this machine."""
    from .profile import machine_profile
    prof = machine_profile()
    if args.json:
        print(json.dumps(prof, indent=2))
        return 0
    hwd = prof["hardware"]
    print(branding.compact())
    print()
    print(f"ai-2     {prof['ai2_version']}")
    print(f"CPU      {hwd['cpu_model']} ({hwd['cpu_variant']} build, {hwd['logical_cores']} cores)")
    print(f"RAM      {hwd['ram_nominal_gib']} GB")
    tier = prof["tier"]
    line = tier["assigned"]
    if tier["configured"] is None:
        line += " (not configured yet; run: sudo ai-2 init --apply)"
    elif tier["configured"] != tier["assigned"]:
        line += f" (configured as {tier['configured']})"
    print(f"Tier     {line}")
    bench = prof["benchmark"]
    if not bench:
        print("AI Score not measured yet; run: ai-2 benchmark")
        return 0
    feel = f" ({bench['feel']})" if bench.get("feel") else ""
    print(f"AI Score {bench.get('ai_score')}/100, {bench.get('tg_tps')} tok/s{feel}")
    caps = prof["capabilities"] or {}
    for key, label in STAR_LABELS.items():
        if key in caps:
            n = caps[key]
            print(f"  {'★' * n}{'☆' * (5 - n)}  {label}")
    return 0


def cmd_init(args) -> int:
    hw = detect()
    tiers = load_tiers()
    tier = tiers[args.tier] if args.tier else assign(hw, tiers)
    config = resolve_config(tier, tiers)
    try:
        backend = get_service_backend(hw.init_system)
        pkg_backend = get_package_backend()
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    if args.revert:
        try:
            done = revert(backend)
        except PermissionError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        print("\n".join("  " + d for d in done) if done else "  nothing recorded to revert")
        print("Reverted AI-2's tuning (packages stay installed). Reboot to drop zram/earlyoom from memory.")
        return 0
    plan = build_plan(hw, tier, config, backend, pkg_backend)
    print(f"Tier {tier.label} on {hw.init_system}, plan:")
    print(render_plan(plan))
    if not args.apply:
        print("\nDry run, nothing changed. Re-run with --apply as root to execute.")
        return 0
    try:
        apply_plan(plan, backend)
    except (PermissionError, RuntimeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print("\nApplied.")
    return 0


def _write_score(data: dict) -> None:
    write_score(data)   # system-wide when root, else per user


def _print_recommendation(rec: dict) -> None:
    local = rec["local"]
    if local:
        print(f"\nRecommended local model: {local['label']} "
              f"({local['params_b']}B {local['quant']})")
    else:
        print("\nNo local model is a good fit for this machine.")
    if rec["remote_suggested"] or not local:
        print("  For anything larger, use remote inference, this machine can hold it "
              "but can't run it fast enough locally.")
        print("  Another computer on your network (ai-2 serve --host 0.0.0.0 --api-key KEY there) "
              "or an API key can run it:\n    ai-2 remote set <url> [--api-key KEY]   then   ai-2 chat --remote")


def cmd_recommend(args) -> int:
    hw = detect()
    score = load_score()
    if score is None:
        print("error: no AI Score yet. Run 'ai-2 benchmark' first.", file=sys.stderr)
        return 1
    catalog = load_catalog()
    params_b = score.get("bench_params_b", 0.5)
    rec = recommend(hw.ram_mib, score.get("tg_tps", 0.0), params_b, catalog)
    print(f"AI Score {score.get('ai_score')} / 100, "
          f"{score.get('tg_tps')} tok/s on a {params_b}B model, {hw.ram_nominal_gib} GB RAM")
    print(f"Reason   {rec['reason']}")
    _print_recommendation(rec)
    return 0


def cmd_benchmark(args) -> int:
    hw = detect()
    runtime_dir = runtime.find_runtime(hw.cpu_variant)
    if runtime_dir is None:
        print(f"error: no llama.cpp runtime found for '{hw.cpu_variant}' variant "
              f"(looked in the standard paths). Install the runtime first.", file=sys.stderr)
        return 1
    model = find_benchmark_model()
    comparable = True
    if model is None:
        env_model = os.environ.get("AI2_TEST_MODEL")
        if env_model and os.path.isfile(env_model):
            # A power user's own workload. Allowed, but the result is marked so
            # it is never mistaken for a comparable AI Score.
            model = env_model
            comparable = False
        else:
            bench = benchmark_model(load_catalog())
            # Benchmarking whatever gguf happens to be on disk (e.g. the model
            # bundled on the ISO) inflates the score: a smaller model runs
            # faster on the same machine. Found on an offline install 2026-08-24
            # (bundled Gemma 270M scored 46 where the fixed model scores 30).
            print(f"error: the AI Score is measured on one fixed model so scores compare "
                  f"across machines, and that model ({bench['label']}, {bench['file_mb']} MB) "
                  f"is not on this computer.\nOnce online, run:  ai-2 model pull {bench['id']}  "
                  f"and then  ai-2 benchmark", file=sys.stderr)
            return 1
    threads = max(1, hw.logical_cores)
    print(f"Benchmarking with {hw.cpu_variant} runtime, {threads} threads, "
          f"model {model.split('/')[-1]} ... (this can take a minute)")
    try:
        data, rec = measure(hw, model, runtime_dir, threads)
    except Exception as exc:
        print(f"error: benchmark failed: {exc}", file=sys.stderr)
        return 1
    data["comparable"] = comparable
    if not comparable:
        print("note: measured on your own model (AI2_TEST_MODEL), not the fixed benchmark "
              "model. This score and the stars are not comparable with other machines; "
              "it is stored marked as such.")
    if args.json:
        print(json.dumps(data, indent=2))
    else:
        print(f"\nAI Score   {data['ai_score']} / 100")
        bar = "#" * (data["ai_score"] // 10) + "." * (10 - data["ai_score"] // 10)
        print(f"           [{bar}]  {data['tg_tps']} tok/s generation, "
              f"{data['pp_tps']} tok/s prompt")
        print(f"           {data.get('feel', '')}")
        if data.get("loaded_backend"):
            print(f"           engine build loaded for this CPU: {data['loaded_backend']}")
        print("\nRecommended for:")
        for key, label in STAR_LABELS.items():
            n = data["capabilities"][key]
            print(f"  {'★' * n}{'☆' * (5 - n)}  {label}")
        _print_recommendation(rec)
    _write_score(data)
    return 0


def _load_score() -> dict | None:
    return load_score()


def _recommended_model(hw) -> dict | None:
    """The catalog entry the stored AI Score points at, or None."""
    score = _load_score()
    if not score:
        return None
    catalog = load_catalog()
    rec = recommend(hw.ram_mib, score.get("tg_tps", 0.0), score.get("bench_params_b", 0.5), catalog)
    return rec["local"]


def _usable_model(hw) -> dict | None:
    """A model to serve/chat with: the one the AI Score recommends when its
    file is actually on disk, else the best model already present (e.g. one
    bundled on the ISO). The recommendation alone is not enough: a user who
    declines the recommended download must still be able to chat with what is
    installed (hit on the 20260826 ISO verify: recommend said Qwen3 1.7B,
    only Qwen2.5 0.5B was on disk, chat refused with "not set up")."""
    from .models import best_present_model
    rec = _recommended_model(hw)
    if rec is not None and runtime.find_model_file(rec["file"]) is not None:
        return rec
    return best_present_model(load_catalog(), hw.ram_mib)


def _no_fit_message(hw) -> str | None:
    """The explanation when models are on disk but none may start on this RAM."""
    from .models import no_fit_message
    catalog = load_catalog()
    return no_fit_message([m["catalog"] for m in installed_models(catalog) if m["id"]], catalog, hw.ram_mib)


PICK_MODEL = "?"   # `--model` given with no value: ask interactively


def _pick_model(hw) -> dict | None:
    """Numbered menu of the catalog models on disk; Enter takes the default
    (the one serve/chat would use anyway). Numbers rather than arrow keys so
    it works in any terminal, over SSH and with a screen reader."""
    have = [m for m in installed_models(load_catalog()) if m["id"]]
    if not have:
        print("error: no catalog model on this computer. Run 'ai-2 wizard' or 'ai-2 model pull'.",
              file=sys.stderr)
        return None
    if not sys.stdin.isatty():
        print("error: --model without a value needs a terminal to choose from; name one: "
              "--model " + " | ".join(m["id"] for m in have), file=sys.stderr)
        return None
    default = _usable_model(hw)
    rec = _recommended_model(hw)
    running = serverstate.read_server()
    default_n = next((i for i, m in enumerate(have, 1) if default and m["id"] == default["id"]), 1)
    print("Models on this computer:")
    for i, m in enumerate(have, 1):
        marks = []
        if rec and m["id"] == rec["id"]:
            marks.append("recommended")
        if running and os.path.realpath(running.get("model_path", "")) == os.path.realpath(m["path"]):
            marks.append("loaded")
        print(f"  {i}) {m['label']}  ({m['id']}, {m['size_mb']} MB)"
              + (f"  [{', '.join(marks)}]" if marks else ""))
    while True:
        try:
            answer = input(f"Choose 1-{len(have)} [{default_n}]: ").strip()
        except EOFError:
            print()
            return None
        if not answer:
            return have[default_n - 1]["catalog"]
        if answer.isdigit() and 1 <= int(answer) <= len(have):
            return have[int(answer) - 1]["catalog"]
        by_id = next((m for m in have if m["id"] == answer), None)
        if by_id:
            return by_id["catalog"]
        print(f"  not a choice: {answer}")


def cmd_runtime_install(args) -> int:
    hw = detect()
    pkg = runtime_package(hw.cpu_variant)
    if pkg is None:
        print(f"error: no runtime package for CPU variant '{hw.cpu_variant}'", file=sys.stderr)
        return 1
    try:
        pkg_backend = get_package_backend()
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    if pkg_backend.is_installed(pkg):
        print(f"{pkg} already installed (runtime at {runtime.find_runtime(hw.cpu_variant)})")
        return 0
    cmd = pkg_backend.install_cmd([pkg])
    print(f"CPU variant {hw.cpu_variant}, installing {pkg}: {' '.join(cmd)}")
    if not args.apply:
        print("Dry run. Re-run with --apply as root to install.")
        return 0
    import subprocess
    try:
        subprocess.run(cmd, check=True)
    except (subprocess.CalledProcessError, PermissionError, FileNotFoundError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(f"Installed. Runtime at {runtime.find_runtime(hw.cpu_variant)}")
    return 0


def cmd_model_pull(args) -> int:
    hw = detect()
    if args.model:
        model = runner._catalog_entry(args.model)
        if model is None:
            print(f"error: '{args.model}' is not in the catalog "
                  f"(ids: {', '.join(m['id'] for m in load_catalog(kind=None))})", file=sys.stderr)
            return 1
    else:
        model = _recommended_model(hw)
        if model is None:
            print("error: no recommendation yet. Run 'ai-2 benchmark' first, or name a "
                  "model: ai-2 model pull <id>", file=sys.stderr)
            return 1
    return runner._pull_model(model, force=args.force)


def cmd_model_list(args) -> int:
    hw = detect()
    catalog = load_catalog(kind=None)
    rec = _recommended_model(hw)
    have = installed_models(catalog)
    running = serverstate.read_server()
    if args.json:
        print(json.dumps([{k: v for k, v in m.items() if k != "catalog"} for m in have], indent=2))
        return 0
    print(f"Models on this computer (download dir {model_dir()}):")
    if not have:
        print("  none yet; run: ai-2 model pull")
    for m in have:
        marks = []
        if rec and m["id"] == rec["id"]:
            marks.append("recommended")
        if running and os.path.realpath(running.get("model_path", "")) == os.path.realpath(m["path"]):
            marks.append("loaded")
        print(f"  {m['id'] or '(not in catalog)':<16} {m['size_mb']:>6} MB  {m['path']}"
              + (f"  [{', '.join(marks)}]" if marks else ""))
    speech = [dict(m, path=p) for m in runner._speech_entries() if (p := runtime.find_model_file(m["file"]))]
    for m in speech:
        print(f"  {m['id']:<16} {os.path.getsize(m['path']) // (1024 * 1024):>6} MB  {m['path']}"
              "  [speech, for ai-2 transcribe]")
    others = [m for m in catalog if not any(h["id"] == m["id"] for h in have)]
    others += [m for m in runner._speech_entries() if not any(s["id"] == m["id"] for s in speech)]
    if others:
        print("Available to download (ai-2 model pull <id>):")
        for m in others:
            kind = {"embedding": "  [for documents, not chat]",
                    "speech": "  [for ai-2 transcribe, not chat]"}.get(m.get("kind"), "")
            print(f"  {m['id']:<24} {m['file_mb']:>6} MB  {m['label']}"
                  + ("  [recommended]" if rec and m["id"] == rec["id"] else "") + kind)
    return 0


def cmd_model_rm(args) -> int:
    model = runner._catalog_entry(args.model)
    if model is None:
        print(f"error: '{args.model}' is not in the catalog", file=sys.stderr)
        return 1
    path = runtime.find_model_file(model["file"])
    if path is None:
        print(f"{model['label']} is not on this computer.")
        return 0
    running = serverstate.read_server()
    if running and os.path.realpath(running.get("model_path", "")) == os.path.realpath(path):
        print("error: the AI server is using this model; run: ai-2 stop", file=sys.stderr)
        return 1
    if not os.access(os.path.dirname(path), os.W_OK):
        print(f"error: no permission to delete {path} (try with sudo)", file=sys.stderr)
        return 1
    size = os.path.getsize(path) // (1024 * 1024)
    os.remove(path)
    print(f"Removed {path} ({size} MB freed). Download again any time: ai-2 model pull {model['id']}")
    return 0


def cmd_model_verify(args) -> int:
    catalog = load_catalog(kind=None) + runner._speech_entries()
    targets = [m for m in catalog if not args.model or m["id"] == args.model]
    if args.model and not targets:
        one = runner._catalog_entry(args.model)
        targets = [one] if one else []
    if args.model and not targets:
        print(f"error: '{args.model}' is not in the catalog", file=sys.stderr)
        return 1
    rc = 0
    checked = 0
    for m in targets:
        path = runtime.find_model_file(m["file"])
        if not path:
            continue
        checked += 1
        if not m.get("sha256"):
            print(f"  ?     {m['id']}  (no checksum in the catalog)")
            continue
        ok = verify_model(path, m["sha256"])
        print(f"  {'ok  ' if ok else 'BAD '}  {m['id']}  {path}")
        if not ok:
            rc = 2
            print(f"        checksum mismatch; delete and download again: ai-2 model rm {m['id']} && ai-2 model pull {m['id']}")
    if not checked:
        print("No catalog model on this computer.")
    return rc


CHAT_CACHE_REUSE = 16
CHAT_BATCH = 32   # prompt tokens the chat model reads before it checks for a cancelled question


def cmd_serve(args) -> int:
    hw = detect()
    runtime_dir = runtime.find_runtime(hw.cpu_variant)
    if runtime_dir is None:
        print(f"error: no llama.cpp runtime for '{hw.cpu_variant}'. Run 'ai-2 runtime install'.",
              file=sys.stderr)
        return 1
    if args.model == PICK_MODEL:
        model = _pick_model(hw)
        if model is None:
            return 1
        args.model = model["id"]
    elif args.model:
        model = runner._catalog_entry(args.model)
        if model is None:
            print(f"error: '{args.model}' is not in the catalog", file=sys.stderr)
            return 1
    else:
        model = _usable_model(hw)
        if model is None:
            too_big = _no_fit_message(hw)
            print(f"error: {too_big}" if too_big else
                  "error: no model on this computer yet. Run 'ai-2 wizard', or name one: "
                  "ai-2 serve --model <id>", file=sys.stderr)
            return 1
    path = runtime.find_model_file(model["file"])
    if path is None:
        print(f"error: {model['file']} not downloaded. Run 'ai-2 model pull {model['id']}'.",
              file=sys.stderr)
        return 1
    threads = max(1, hw.logical_cores)
    defaults = runtime_defaults(model["id"])
    embedding = model.get("kind", "chat") == "embedding"
    if embedding:
        # `ai-2 doc`'s server: embeddings only, its own port and record, and
        # never resident (the persistent tiers' "keep the chat loaded" does
        # not extend to a second model nobody is talking to).
        from . import doc as docmod
        if args.port == 8080:
            args.port = docmod.EMBED_PORT
        ctx = args.ctx or int(model["ctx"])
        idle_arg = args.idle_timeout if args.idle_timeout is not None else runner.EMBED_IDLE_OR(defaults)
    else:
        idle_arg = defaults["idle_timeout_s"] if args.idle_timeout is None else args.idle_timeout
        ctx = args.ctx or defaults["ctx"]
    idle = None if idle_arg == 0 else idle_arg
    record = serverstate.CHAT
    if embedding:
        record = serverstate.EMBED2 if args.port == docmod.EMBED_PORT2 else serverstate.EMBED
    api_key = args.api_key or os.environ.get("AI2_API_KEY")
    if args.host not in ("127.0.0.1", "localhost", "::1") and not api_key and not args.insecure:
        print(f"error: binding to {args.host} exposes the AI to the network. Give it "
              "--api-key KEY (or AI2_API_KEY) so other devices must authenticate, or "
              "pass --insecure if this network is trusted.", file=sys.stderr)
        return 1
    if running := serverstate.read_server(record):
        print(f"error: a server is already running (pid {running['pid']}, model "
              f"{running['model'] or '?'}, port {running['port']}). Stop it with: ai-2 stop",
              file=sys.stderr)
        return 1
    if embedding:
        print(f"Serving {model['label']} for document retrieval (embeddings only, no chat) with the "
              f"{hw.cpu_variant} runtime, {threads} threads, chunks up to {ctx} tokens, on "
              f"http://{args.host}:{args.port}/v1/embeddings")
    else:
        print(f"Serving {model['label']} with the {hw.cpu_variant} runtime, {threads} threads, "
              f"ctx {ctx}, on http://{args.host}:{args.port}/ "
              f"(OpenAI-compatible /v1/chat/completions)")
    if idle:
        print(f"On demand: exits after {idle} s without requests"
              f"{' (tier ' + installed_tier_id() + ')' if args.idle_timeout is None and installed_tier_id() else ''}. Ctrl-C stops it.")
    if api_key:
        print("Clients must send  Authorization: Bearer <key>")
    warning = serve_preflight(model)
    if warning:
        print(f"warning: {warning}")
    warm = None
    if embedding:
        # non-causal models refuse an input longer than the physical batch
        extra = ["--embeddings", "-b", str(ctx), "-ub", str(ctx)]
    else:
        sampling = sampling_args(model)
        if sampling:
            print("Sampling as the model card recommends: " + " ".join(sampling))
        # The model looks for a cancelled question only between batches, and the
        # default batch holds a whole prompt, so a question nobody waits for any
        # more kept both cores of the 2011 laptop for 47 s. With 32 it stopped in
        # 6 s, and the first word came 1.6 s later (57.4 s, not 55.8 s).
        extra = ["-b", str(CHAT_BATCH), "-ub", str(CHAT_BATCH)]
        # When the oldest messages of a conversation leave, the rest need not be
        # read again: 12 to 15 s a question instead of 54 to 63 s (RMM-PC).
        extra += ["--cache-reuse", str(CHAT_CACHE_REUSE)]
        extra += sampling + persona.ui_config_args(persona.system_prompt(model["label"]))
        if args.host in gopher.LOCAL_NAMES and not api_key:
            # Saving and restoring slots is a door into the server, so only on this computer.
            from . import warmstart
            directory = warmstart.state_dir()
            if directory:
                system = persona.system_prompt(model["label"])
                name = warmstart.file_name(model["id"], path, system, ctx, CHAT_BATCH,
                                           os.path.join(runtime_dir, "llama-server"))
                warm = warmstart.WarmStart(f"http://127.0.0.1:{args.port}", directory, name, system)
                extra += ["--slot-save-path", directory]
    return serve(runtime_dir, path, threads, ctx=ctx, host=args.host,
                 port=args.port, idle_timeout_s=idle, api_key=api_key, model_id=model["id"],
                 extra_args=extra, record=record, warm=warm)


def _as_invoking_user() -> str | None:
    """Under sudo, point HOME (and the XDG dirs) at the invoking user so the
    per-user score and models are what gets checked. Returns the user name."""
    user = os.environ.get("SUDO_USER")
    if os.geteuid() != 0 or not user or user == "root":
        return None
    import pwd
    try:
        home = pwd.getpwnam(user).pw_dir
    except KeyError:
        return None
    os.environ["HOME"] = home
    for var in ("XDG_CONFIG_HOME", "XDG_STATE_HOME", "XDG_DATA_HOME"):
        os.environ.pop(var, None)
    return user


def cmd_accessibility(args) -> int:
    from . import a11y
    return a11y.setup() if args.action == "setup" else a11y.status()


def _start_chat_server(args, hw, url: str) -> dict | None:
    """Start the chat server detached and wait until it reports ready. The model
    it runs, or None with the reason printed."""
    import subprocess
    runtime_dir = runtime.find_runtime(hw.cpu_variant)
    model = runner._catalog_entry(args.model) if args.model else _usable_model(hw)
    too_big = _no_fit_message(hw) if model is None else None
    if too_big:
        print(f"error: {too_big}", file=sys.stderr)
        return None
    if runtime_dir is None or model is None or runtime.find_model_file(model["file"]) is None:
        print("AI-2 is not set up on this computer yet. Run:  ai-2 wizard", file=sys.stderr)
        return None
    state_dir = serverstate.state_dir()
    os.makedirs(state_dir, exist_ok=True)
    log = open(serverstate.log_file(), "ab")
    cmd = [sys.executable, "-m", "ai2.cli", "serve", "--port", str(args.port)]
    if args.idle_timeout is not None:
        cmd += ["--idle-timeout", str(args.idle_timeout)]
    if args.model:
        cmd += ["--model", model["id"]]
    child = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                             start_new_session=True,
                             cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    # whole lines, no dot spinner: screen readers only follow completed
    # lines, and the sighted cost of a line every 10 s is nil
    print(f"Starting the AI ({model['label']}) ... this takes a moment on a slow disk", flush=True)
    if not runner.wait_until_ready(child, url, args.wait, serverstate.log_file()):
        return None
    return model


CHAT_APP = "ai-2-gopher"
CHAT_BROWSER = "firefox-esr"


def _chat_app() -> str | None:
    """The AI-2 Gopher app, when this computer has it. A package of its own, so
    a machine without it keeps the browser chat."""
    import shutil
    return shutil.which(CHAT_APP)


def _chat_browser() -> str | None:
    """Firefox ESR, which comes with AI-2 (Rafael, 2026-11-05). On RMM-PC, whose
    CPU has no SSE4.1, the chat page crashed Epiphany's WebKit on 4 of 11 starts
    and Firefox ESR on 0 of 8. Someone who removed it gets their default browser."""
    import shutil
    return shutil.which(CHAT_BROWSER)


def _open_chat_page(url: str) -> None:
    """Open the chat page in Firefox ESR, or the default browser without it."""
    import subprocess
    try:
        subprocess.Popen([_chat_browser() or "xdg-open", url], stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    except FileNotFoundError:
        print("Open that address in your browser.")


def _wants_chat_app(args) -> bool:
    """AI-2 Chat is the app (Rafael, 2026-11-02), unless the command asked for
    something only the other chats do. A screen reader stays on the terminal
    chat, the tested path, until the app has been tested with Orca."""
    from . import a11y
    if (args.terminal or args.browser or args.no_browser or args.model or args.speak
            or args.port != 8080 or args.idle_timeout is not None):
        return False
    if not os.environ.get("DISPLAY") and not os.environ.get("WAYLAND_DISPLAY"):
        return False
    return _chat_app() is not None and not a11y.reader_active()


def _open_chat_app() -> bool:
    """Start `ai-2 gopher` if it is not answering, then open the app on the
    chat page. Started directly: xdg-open on XFCE hands a gopher:// address to
    the web browser even when the app is the registered handler. The model
    starts with the first question, and the server stays until `ai-2 stop`. The
    app stays open by itself, and a second start only points the open window at
    this address, so nothing here waits for it."""
    import subprocess
    import time
    from . import gopher
    with serverstate.start_lock(serverstate.GOPHER):
        if not gopher.offers_chat():
            print("Starting the chat ...", flush=True)
            os.makedirs(serverstate.state_dir(), exist_ok=True)
            with open(serverstate.log_file(serverstate.GOPHER), "ab") as log:
                server = subprocess.Popen([sys.executable, "-m", "ai2.cli", "gopher", "--for-chat"],
                                          stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                                          start_new_session=True,
                                          cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
            deadline = time.monotonic() + 60       # a cold start from a slow disk
            while not gopher.offers_chat():
                if server.poll() is not None or time.monotonic() > deadline:
                    print(f"The chat could not start on port {gopher.PORT} "
                          f"(see {serverstate.log_file(serverstate.GOPHER)}).", file=sys.stderr)
                    return False
                time.sleep(0.5)
    try:
        subprocess.Popen([CHAT_APP, gopher.chat_url()], stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    except OSError as exc:
        print(f"{CHAT_APP} could not start ({exc}).", file=sys.stderr)
        return False
    return True


def cmd_chat(args) -> int:
    """Chat with the local AI: in the AI-2 Gopher app when this computer has it,
    otherwise start the AI server on demand, detached, and open its chat page in
    the browser. That server stops itself when idle."""
    import os
    import subprocess
    import time
    hw = detect()
    cfg = remote.load()
    if args.remote and cfg is None:
        print("error: no remote AI configured. Set one up with:  ai-2 remote set <url> [--api-key KEY]",
              file=sys.stderr)
        return 1
    if cfg is not None and (args.remote or (cfg.get("default") and not args.local)):
        return _chat_remote(args, cfg)
    if cfg is not None and not args.local:
        print(f"(a remote AI is configured, {remote.describe(cfg)}; ai-2 chat --remote uses it)")
    if _wants_chat_app(args):
        if _open_chat_app():
            return 0
        print("Opening the browser chat instead.")
    url = f"http://127.0.0.1:{args.port}/"
    if args.model == PICK_MODEL:
        picked = _pick_model(hw)
        if picked is None:
            return 1
        args.model = picked["id"]
    running = serverstate.read_server()
    if running and args.model and running.get("model") and running["model"] != args.model:
        print(f"The AI is already running with {running['model']}, not {args.model}. "
              f"Stop it first:  ai-2 stop", file=sys.stderr)
        return 1
    started_here = False
    model = None
    if not runner._server_ready(url):
        with serverstate.start_lock():
            if not runner._server_ready(url):     # another command may have just started it
                model = _start_chat_server(args, hw, url)
                if model is None:
                    return 1
                started_here = True
    expected = model or runner._catalog_entry(args.model or "")
    if expected is None and running and running.get("port") == args.port:
        expected = runner._catalog_entry(running.get("model") or "")
    problem = runner.endpoint_problem(url, args.port, expected["file"] if expected else None)
    if problem:
        print(f"error: {problem}", file=sys.stderr)
        return 1
    if started_here:
        # Only this invocation knows what timeout it started the server with
        # (0 means keep running, as for `ai-2 serve`).
        idle = args.idle_timeout if args.idle_timeout is not None else runtime_defaults(model["id"])["idle_timeout_s"]
        how = f"it stops by itself after {idle} s without use" if idle else "it keeps running"
    else:
        how = "it was already running"
    print(f"Chat with the AI at {url}  ({how}; ai-2 stop ends it now)")
    running_id = (serverstate.read_server() or {}).get("model") or (args.model or "")
    running_model = runner._catalog_entry(running_id) if running_id else None
    if running_model and is_starter(running_model):
        print(f"Note: {running_model['label']} is a very small starter model; it can get facts "
              "and simple math wrong. Bigger models:  ai-2 model list")
    from . import a11y
    reader = not args.terminal and not args.no_browser and a11y.reader_active()
    if args.terminal or reader or (not args.no_browser
                                   and not os.environ.get("DISPLAY") and not os.environ.get("WAYLAND_DISPLAY")):
        from .chatterm import CHARS_PER_CONTEXT_TOKEN, repl
        if reader:
            print("A screen reader is running, so chatting right here instead of the app "
                  "(ai-2 chat --terminal does this anywhere; add --speak for spoken answers).")
        elif not args.terminal:
            print("No graphical display, so chatting right here (ai-2 chat --terminal does this anywhere).")
        speaker = None
        if args.speak:
            if not a11y.speech_available():
                print("Spoken chat needs a speech engine. Set one up with:  ai-2 accessibility setup")
                return 1
            speaker = a11y.Speaker()
        streaming = args.stream or os.environ.get("AI2_CHAT_STREAM") == "1"
        try:
            label = running_model["label"] if running_model else "a small language model"
            return repl(url, streaming=streaming,
                        speak=speaker.speak if speaker else None,
                        system=persona.system_prompt(label),
                        budget=runtime_defaults(running_id or None)["ctx"] * CHARS_PER_CONTEXT_TOKEN)
        finally:
            if speaker:
                speaker.close()
    if not args.no_browser:
        if not args.browser and _chat_app() is None:
            print(f"For chat without a browser:  sudo pacman -S {CHAT_APP}")
        _open_chat_page(url)
    return 0


def _chat_remote(args, cfg: dict) -> int:
    """Chat with the configured remote AI. Says where the messages go first.
    A llama-server remote has a chat page of its own, so the browser opens
    it directly; anything else (an API provider) is a terminal chat."""
    import functools
    import os
    import subprocess
    from . import a11y
    from .chatterm import repl, stream_reply
    print(f"Talking to {remote.describe(cfg)}. Your messages leave this computer.")
    info = remote.probe(cfg)
    if not info["ok"]:
        print(f"error: cannot reach {cfg['url']}: {info['error']}  (ai-2 remote test)", file=sys.stderr)
        return 1
    if cfg.get("model") and info["models"] and cfg["model"] not in info["models"]:
        print(f"warning: the remote does not list model {cfg['model']}; it lists "
              + ", ".join(info["models"][:5]))
    reader = not args.terminal and not args.no_browser and a11y.reader_active()
    headless = not os.environ.get("DISPLAY") and not os.environ.get("WAYLAND_DISPLAY")
    if not (args.terminal or reader or args.no_browser or headless) and info["web_ui"]:
        print(f"Chat with the AI at {cfg['url']}/  (the remote's own chat page"
              + (f"; enter the API key {remote.masked_key(cfg)} in its settings" if cfg.get("api_key") else "")
              + ")")
        try:
            subprocess.Popen(["xdg-open", cfg["url"] + "/"], stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        except FileNotFoundError:
            print("Open that address in your browser.")
        return 0
    if not args.terminal and not info["web_ui"] and not args.no_browser:
        print("This remote has no chat page of its own, so chatting right here.")
    speaker = None
    if args.speak:
        if not a11y.speech_available():
            print("Spoken chat needs a speech engine. Set one up with:  ai-2 accessibility setup")
            return 1
        speaker = a11y.Speaker()
    label = cfg.get("model") or (info["models"][0] if info["models"] else "a language model")
    stream = functools.partial(stream_reply, headers=remote.headers(cfg), model=cfg.get("model"))
    streaming = args.stream or os.environ.get("AI2_CHAT_STREAM") == "1"
    try:
        return repl(cfg["url"], stream=stream, streaming=streaming,
                    speak=speaker.speak if speaker else None,
                    system=persona.system_prompt(label, local=False))
    finally:
        if speaker:
            speaker.close()


def _question_embedder(hw, wait: int, idle_timeout: int | None):
    """embed_query(model_id, text) for the servers that search Knowledge Packs."""
    from . import doc as docmod

    def embed_query(model_id, text):
        """The question's vector, from the server for this model, started or
        swapped in when needed (one port, so Knowledge Packs built with two
        models take turns). Asked for every question: a server remembered from
        an earlier one may have stopped since."""
        model = runner._catalog_entry(model_id)
        if model is None:
            raise RuntimeError(f"{model_id} is not in this AI-2's catalog")
        if runtime.find_model_file(model["file"]) is None:
            raise RuntimeError(f"{model['label']} is not downloaded here")
        url = _ensure_embed(hw, model, wait, idle_timeout=idle_timeout)
        if url is None:
            raise RuntimeError("the embedding server is busy or did not start")
        return docmod.EmbedClient(url, model).embed_query(text)
    return embed_query


def _resident_embedder() -> str | None:
    return (_loaded_embedders() or [None])[0]


def cmd_gopher(args) -> int:
    """`ai-2 gopher`: serve the Knowledge Packs over Gopher, so any machine on
    the network can ask them without AI-2 on it."""
    import socket
    from . import doc as docmod
    from . import gopher
    hw = detect()
    names = docmod.list_collections()
    if not names and args.host not in gopher.LOOPBACK:
        print("Nothing is indexed on this computer yet. Install a pack with:  "
              "ai-2 knowledge install ai2-help", file=sys.stderr)
        return 1
    from .chatstore import Store
    from .chatterm import CHARS_PER_CONTEXT_TOKEN
    usable = _usable_model(hw)
    context = runtime_defaults(usable["id"] if usable else None)["ctx"]

    def chat_reply(history):
        """The same model and system prompt as `ai-2 chat`, started on first use."""
        from .chatterm import LocalReply
        model = _usable_model(hw)
        if model is None:
            raise RuntimeError(_no_fit_message(hw) or tr("No chat model on this computer yet. Run:  ai-2 wizard"))
        url = runner._ensure_server(hw, model, 8080, serverstate.CHAT)
        if url is None:
            raise RuntimeError(tr("The AI could not start. See:  ai-2 doctor"))
        system = {"role": "system", "content": persona.system_prompt(model["label"])}
        return LocalReply(url, [system] + history)

    advertise = args.advertise
    if advertise is None:
        advertise = args.host if args.host not in ("0.0.0.0", "::") else socket.gethostname()
    try:
        server = gopher.serve(_question_embedder(hw, args.wait, 0), host=args.host, port=args.port,
                              everything=args.all, advertise=advertise, workers=args.workers,
                              chat_reply=chat_reply, chat_store=Store(),
                              chat_budget=context * CHARS_PER_CONTEXT_TOKEN,
                              resident=_resident_embedder)
    except OSError as exc:
        print(f"error: cannot listen on {args.host}:{args.port} ({exc})", file=sys.stderr)
        return 1
    from . import pack as packmod
    shared = [n for n in names if args.all or packmod.manifest_of(n) is not None]
    print(f"Serving {len(shared)} collection(s) over Gopher at gopher://{advertise}:{args.port}/")
    print("  " + ", ".join(shared))
    if args.host == "0.0.0.0":
        print("Anything on this network can read them, including your own documents, because --all was given."
              if args.all else
              "Anything on this network can read them. Your own documents are not served; --all would add them.")
    else:
        print("Only this computer can reach it (--host 0.0.0.0 shares it with the network).")
    print("Chat with the AI is on the first menu, for this computer only.")
    print(f"{args.workers} question at a time; the rest wait." if args.workers == 1
          else f"Up to {args.workers} questions at a time; the rest wait.")
    print("Stop with Ctrl-C.")
    if args.for_chat:              # so that `ai-2 stop` can end it; one you started yourself is yours
        serverstate.write_server(os.getpid(), "", "", args.port, args.host, name=serverstate.GOPHER)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        server.server_close()
        if args.for_chat:
            serverstate.clear_server(serverstate.GOPHER)
    return 0


def share_server(host: str, port: int, library, wait: int = 180):
    """The server of `ai-2 share`, for the command and for the Knowledge Packs window."""
    from . import webshare
    return webshare.serve(host, port, library,
                          _question_embedder(detect(), wait, webshare.SEARCH_IDLE), _resident_embedder)


def cmd_share(args) -> int:
    """`ai-2 share`: the Knowledge Packs as web pages for the devices on the
    local network that have only a browser, until Ctrl-C."""
    from . import pack as packmod
    from . import webshare
    host = args.host
    if host is None:
        found = webshare.addresses()
        if not found:
            print("This computer has no address on a local network. Connect it to the Wi-Fi or by cable, "
                  "then run this again.", file=sys.stderr)
            return 1
        if len(found) > 1:
            print("This computer has more than one network address. Choose the one to share on:", file=sys.stderr)
            for card, address in found:
                print(f"  ai-2 share --host {address}      ({card})", file=sys.stderr)
            return 1
        host = found[0][1]
    problem = webshare.address_problem(host)
    if problem:
        print(f"error: {problem}", file=sys.stderr)
        return 1
    library = webshare.Library(on_stop=lambda title: print(
        f"No longer shared: {title}. It was changed or removed. To share it as it is now, stop with Ctrl-C "
        "and start again.", flush=True))
    for name, reason in library.held.items():
        print(f"Not shared: {name}, because {reason}.", file=sys.stderr)
        if packmod.local_documents(name):
            known = (packmod.manifest_of(name) or {}).get("id")
            if packmod.catalog_entry(str(known)):
                again = f"ai-2 knowledge install {known}" + (f" --as {name}" if name != known else "")
                print("  To share it, install it again; your documents are moved to a collection of your own:\n"
                      f"    {again}", file=sys.stderr)
            else:
                print("  To share it, take each of your documents out of it (the files themselves stay):\n"
                      f"    ai-2 doc forget DOCUMENT --in {name}", file=sys.stderr)
    packs = library.packs()
    if not packs:
        print("There is no Knowledge Pack to share. See which ones there are with:  ai-2 knowledge available",
              file=sys.stderr)
        return 1
    try:
        server = share_server(host, args.port, library, args.wait)
    except (OSError, OverflowError) as exc:
        print(f"error: cannot listen on {host}:{args.port} ({exc})", file=sys.stderr)
        return 1
    try:
        print(f"Sharing {len(packs)} Knowledge Pack{'s' if len(packs) != 1 else ''}:")
        for p in packs:
            print(f"  {p.title}")
        print(f"\nOpen this address in the browser of a device on the same network:\n\n"
              f"  http://{host}:{server.server_address[1]}/\n")
        if host.startswith("127."):
            print("Only this computer can reach that address.")
        else:
            print("Everyone who can reach that address can read these Knowledge Packs, without a password.")
        print("Your own documents and your chats are not shared.")
        print("Stop with Ctrl-C.", flush=True)
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped. Nothing is shared now.")
    finally:
        server.server_close()
    return 0


def cmd_transcribe(args) -> int:
    """`ai-2 transcribe FILE`: speech to text with whisper.cpp, into FILE.txt."""
    from . import speech, workflows
    hw = detect()
    runtime_dir = speech.find_runtime()
    if runtime_dir is None:
        print(f"error: the speech engine is not installed. Install it with:  "
              f"sudo pacman -S {speech.RUNTIME_PACKAGE}", file=sys.stderr)
        return 1
    if not os.path.isfile(args.file):
        print(f"error: no such file: {args.file}", file=sys.stderr)
        return 1
    model = speech.speech_model(args.model or workflows.speech_model_id(hw))
    if model is None:
        print(f"error: unknown speech model '{args.model}' (tiny, base or small)", file=sys.stderr)
        return 1
    path = runtime.find_model_file(model["file"])
    if path is None:
        print(f"{model['label']} ({model['file_mb']} MB) is not on this computer yet; downloading it.")
        if runner._pull_model(model) != 0:
            return 1
        path = runtime.find_model_file(model["file"])
    out = args.output or os.path.splitext(args.file)[0] + ".txt"
    if not out.endswith(".txt"):
        out += ".txt"
    print(speech.WAIT_NOTE, flush=True)
    try:
        # whisper-cli's own default is min(4, cores): the encoder does not scale
        # past that and spinning threads cost more than they give (16 threads
        # spent 5 CPU-minutes on a 5-second clip on the laptop, 2026-09-15)
        text = speech.transcribe(runtime_dir, path, args.file, args.lang, max(1, min(4, hw.logical_cores)), out)
    except RuntimeError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print()
    print(text)
    print(f"\nWritten to {out}  ({model['label']}, language {args.lang})")
    return 0


def cmd_remote(args) -> int:
    action = args.remote_cmd
    if action == "set":
        key = args.api_key
        if args.api_key_stdin:
            key = sys.stdin.readline().strip()
            if not key:
                print("error: no API key on stdin", file=sys.stderr)
                return 1
        p = remote.save(args.url, key, args.model, args.default)
        cfg = remote.load()
        if not args.url.strip().startswith(("http://", "https://")):
            scheme = cfg["url"].split(":", 1)[0]
            print(f"No http:// or https:// given, so it was saved as {scheme}://"
                  + ("  (an address on the internet, where an API key must not travel in the clear)"
                     if scheme == "https" else "  (a computer on your own network)"))
        print(f"Remote AI: {remote.describe(cfg)}, API key {remote.masked_key(cfg)}, saved in {p} (mode 600).")
        print("ai-2 chat uses it " + ("by default now (ai-2 chat --local for this computer's own AI)."
                                      if cfg["default"] else "with --remote (ai-2 remote default on to always use it)."))
        info = remote.probe(cfg)
        if info["ok"]:
            print("Reachable." + (f" Models: {', '.join(info['models'][:8])}" if info["models"] else "")
                  + (" Has a chat page." if info["web_ui"] else ""))
        else:
            print(f"warning: not reachable right now: {info['error']}")
        return 0
    cfg = remote.load()
    if action == "show":
        if cfg is None:
            print("No remote AI configured. Set one up with:  ai-2 remote set <url> [--api-key KEY]")
            return 0
        print(f"Remote AI: {remote.describe(cfg)}")
        print(f"API key:   {remote.masked_key(cfg)}")
        print(f"Default:   {'yes, ai-2 chat talks to it (--local for this computer)' if cfg.get('default') else 'no, only with ai-2 chat --remote'}")
        print(f"File:      {remote.path()}")
        return 0
    if action == "test":
        if cfg is None:
            print("error: no remote AI configured", file=sys.stderr)
            return 1
        info = remote.probe(cfg)
        if not info["ok"]:
            print(f"{cfg['url']}: NOT reachable: {info['error']}")
            return 1
        print(f"{cfg['url']}: reachable" + (", has a chat page (llama-server)" if info["web_ui"] else ""))
        if info["models"]:
            print("Models: " + ", ".join(info["models"][:20]))
        if cfg.get("model") and info["models"] and cfg["model"] not in info["models"]:
            print(f"warning: model {cfg['model']} is not in that list")
            return 1
        return 0
    if action == "default":
        cfg = remote.set_default(args.state == "on")
        if cfg is None:
            print("error: no remote AI configured", file=sys.stderr)
            return 1
        print("ai-2 chat now talks to " + (f"{cfg['url']} (--local for this computer's own AI)" if cfg["default"]
                                           else "this computer's own AI (--remote for the remote one)"))
        return 0
    if action == "clear":
        print("Removed." if remote.clear() else "Nothing configured.")
        return 0
    return 1


def cmd_workflow(args) -> int:
    """What this computer can be used for: profiles gated by the tier's
    grants and the AI Score's stars, with the remote AI as the way out."""
    from . import workflows
    hw = detect()
    score = _load_score()
    catalog = load_catalog(kind=None)   # profiles may name embedding models
    profiles = workflows.load_profiles()
    rec = _recommended_model(hw) if score else None
    cfg = remote.load()

    def ev(p):
        return workflows.evaluate(p, hw, score, rec, cfg, runtime.find_model_file, catalog)

    action = args.workflow_cmd or "list"
    if action == "list":
        print(workflows.render_list([ev(p) for p in profiles]))
        return 0
    if action == "status":
        print(workflows.render_status([ev(p) for p in profiles]))
        return 0
    profile = workflows.get_profile(args.name, profiles)
    if profile is None:
        print(f"error: no workflow '{args.name}' (names: {', '.join(p['id'] for p in profiles)})",
              file=sys.stderr)
        return 1
    r = ev(profile)
    if action == "info":
        print(workflows.render_info(r))
        return 0
    # install: models pulled, packages printed (read-only toward the system)
    if r["verdict"] == "unavailable":
        print(f"error: {r['why']}", file=sys.stderr)
        return 1
    if r["verdict"] == "unknown":
        print("error: run  ai-2 benchmark  first, the score decides what fits", file=sys.stderr)
        return 1
    models, pacman_line = workflows.install_plan(r)
    rc = 0
    if r["verdict"] == "slow":
        print(f"Note: {r['why']}. Setting it up anyway.")
    for m in models:
        rc = runner._pull_model(m) or rc
    if pacman_line:
        print("Packages this workflow needs, not installed by ai-2 in this version; run:")
        print(f"  {pacman_line}")
    if not models and not pacman_line:
        print("Nothing to download or install.")
    if r["verdict"] == "remote":
        print(f"On this computer it runs through the remote AI: {r['why'].split('; ', 1)[-1]}")
    if profile.get("usage"):
        print("How to use it:")
        for u in profile["usage"]:
            print(f"  {u}")
    return rc


def cmd_doctor(args) -> int:
    """Read-only health check of the AI-2 setup on this machine."""
    from .doctor import render, run_checks, verdict
    user = _as_invoking_user()
    hw = detect()
    try:
        backend = get_service_backend(hw.init_system)
    except ValueError:
        backend = None
    checks = run_checks(hw, backend)
    print(branding.compact())
    print()
    if user:
        print(f"  (checking the files of user {user})")
    print(render(checks))
    rc = verdict(checks)
    print("\n" + {0: "Everything looks fine.", 1: "Some warnings, see above.",
                   2: "Something is broken, see the FAIL lines."}[rc])
    return rc


def cmd_report(args) -> int:
    """Write a bug-report file (hardware, checks, packages, state, server log tail)."""
    from .doctor import report_text, run_checks
    _as_invoking_user()
    hw = detect()
    try:
        backend = get_service_backend(hw.init_system)
    except ValueError:
        backend = None
    text = report_text(hw, run_checks(hw, backend))
    out = args.output or os.path.expanduser("~/ai2-report.txt")
    with open(out, "w") as fh:
        fh.write(text)
    print(f"Report written to {out}. Attach it to an issue at "
          "https://github.com/ProWoos-Devs/ai-2/issues (it contains no prompts or chat text).")
    return 0


def cmd_stop(args) -> int:
    """Stop the on-demand servers started by serve/chat/doc and free their RAM."""
    stopped = 0
    for name, what in ((serverstate.GOPHER, "the chat menu"), (serverstate.CHAT, "the AI"),
                       (serverstate.EMBED, "the document index server"),
                       (serverstate.EMBED2, "the second document index server")):
        running = serverstate.read_server(name)
        if not running:
            continue
        detail = running.get("model") or running.get("model_path") or f"port {running.get('port')}"
        print(f"Stopping {what} ({detail}, pid {running['pid']}) ...")
        serverstate.stop_server(name=name)
        stopped += 1
    if not stopped:
        print("No AI-2 server is running.")
        return 0
    print("Stopped.")
    return 0


def cmd_update_check(args, sleep=None) -> int:
    """The shared passive update check: refresh the cached count (at most once
    per --max-age hours) and optionally raise a desktop notification. The
    login-shell hint (/etc/profile.d/ai2-updates.sh) reads the same cache.

    With --every HOURS it keeps going for the life of the session (the
    desktop autostart uses this), because a check that runs once at login
    never runs on a machine that is never logged out (rafaminu-pc, up for a
    day with two releases published and nothing announced, 2026-09-04). On
    those later rounds the bubble is raised only when a FRESH check found
    something, so a bubble still on screen is not stacked every round.

    No bubble while Software Updates (pamac) is open: it already lists the
    same updates. That round's bubble is owed, not dropped, so if pamac is
    closed without updating, the next round still says so; if the user did
    update, the next check finds nothing and stays quiet.

    One bubble at a time. A holder stays alive until its bubble is clicked or
    dismissed, so raising another at the next round piles up duplicates: three
    identical ones were found stacked on a reference machine on 2026-09-18,
    which is easier to ignore than one. While the previous bubble is still on
    screen this round says nothing; the reminder is already there.

    A failed check is retried in minutes, not at the next interval. The one
    that failed on that same machine left it a whole day behind, not because
    six hours is too long but because nothing looked again sooner."""
    import time
    from . import software, sysinfo, updates
    if sysinfo.is_live_session():
        # From the stick there is nothing to keep up to date: whatever is
        # installed lives in RAM, takes memory the installer wants, and is gone
        # at the next boot. Rafael was asked to update `gpm` from the live
        # desktop minutes before installing (2026-09-19); the installed system
        # offers the same update, which is where it belongs.
        print("This is the live session from the USB stick; updates are checked once AI-2 is installed.",
              flush=True)
        return 0
    sleep = sleep or time.sleep
    owed = True                       # the login round always reminds
    max_age = args.max_age
    holder = None                     # pid of the process holding a bubble up
    while True:
        if args.notify:
            # What stopped unexpectedly since the last notice (ai2/crashes.py):
            # one plain bubble, then remembered, so it is said once.
            from . import crashes
            try:
                if crashes.notify_new():
                    print("Told about a program that stopped unexpectedly (ai-2 crashes).", flush=True)
            except Exception as exc:  # noqa: BLE001 - never let the crash notice break the update loop
                print(f"Crash notice skipped: {exc}", flush=True)
        cached = bool(max_age) and updates.state_is_fresh(max_age)
        st = (updates.load_state() or {}) if cached else (updates.check_now() or updates.load_state() or {})
        count = st.get("count")
        if count is None:
            print("No update information (offline, or pamac-checkupdates missing).", flush=True)
        else:
            due = args.notify and count and (owed or not cached)
            owed = False
            if due and software.gui_running():
                owed = True
                print("Software Updates is open, so no desktop notification.", flush=True)
            elif due and updates.bubble_alive(holder):
                print("The bubble from the previous check is still on screen.", flush=True)
            elif due:
                holder = updates.notify(count)
            print(f"{count} update(s) available. Update with:  ai-2 update"
                  if count else "The system is current.", flush=True)
        if not args.every:
            return 0
        owed = owed and count is not None
        # A round that only reads the cache announces nothing new, so after
        # the login round the cache may be at most one interval old: with
        # --max-age 20 --every 6 both machines woke every 6 hours, found a
        # 12-hour-old cache still "fresh", and so never saw a release
        # published that morning (2026-09-16, ai-2 0.16.0).
        max_age = min(args.max_age, args.every) if args.max_age else args.every
        # A round that could not reach the checker (asleep wifi, a daemon not
        # answering) has learnt nothing, so it waits minutes rather than hours.
        sleep(updates.RECHECK_S if count is None else args.every * 3600)


def cmd_update(args) -> int:
    """Update everything. AI-2, the AI engine, the model catalog and the rest
    of the system come from the same rolling repositories, so there is one
    update and this is it."""
    from . import software
    if args.gui:
        if software.open_gui(updates=True):
            print("Opened Add/Remove Software on its updates page.")
            return 0
        print("The graphical package manager is not installed on this computer. "
              "Add it with:  ai-2 install pamac\nUpdating here instead.\n")
    rc = software.update()
    if rc == 0:
        # Finish the update for this account (ai2/migrate.py). A failure here
        # is reported but does not turn a completed upgrade into a failed one.
        from . import migrate
        migrate.run_pending()
        _mention_knowledge_packs()
    return rc


def cmd_owner_setup(args) -> int:
    """Install for another owner (ai2/owner.py): --prepare inside the target
    during the install; without flags, as root at the first boot, the
    owner's account."""
    from . import owner
    if os.geteuid() != 0:
        print("This needs root:  sudo ai-2 owner-setup")
        return 1
    if args.prepare:
        return owner.prepare()
    owner._system_lang()
    return owner.run_setup(reboot=not args.no_reboot)


def cmd_crashes(args) -> int:
    """List what stopped unexpectedly for this account (ai2/crashes.py)."""
    from . import crashes
    return crashes.listing()


def cmd_migrate(args) -> int:
    """Run the per-user migrations an update left pending (see ai2/migrate.py).
    The login hook runs this with --quiet; `ai-2 update` runs the same thing
    after the upgrade. --pending only lists them, exit 0 when there are any."""
    from . import migrate, sysinfo
    if args.pending:
        names = migrate.pending()
        for name in names:
            print(f"{name}  {migrate.describe(os.path.join(migrate.MIGRATIONS_DIR, name))}")
        return 0 if names else 1
    if sysinfo.is_live_session():
        if not args.quiet:
            print("This is the live session from the USB stick; nothing to finish here.")
        return 0
    if args.quiet:
        return migrate.run_quietly()
    completed, failed = migrate.run_pending()
    if not completed and failed is None:
        print("Nothing pending: this account is up to date with the installed AI-2.")
    return 1 if failed else 0


def cmd_maps(args) -> int:
    """Map regions for ai-2 route: list, available, build, remove."""
    from . import maps
    if args.maps_cmd == "list":
        have = maps.installed()
        print(tr("Map regions on this computer:"))
        if not have:
            print("  " + tr("none yet"))
        for r in have:
            print(f"  {r['id']:<20} " + tr("{name}, data of {date}, {size} MB").format(
                name=r["manifest"].get("name", ""), date=r["manifest"].get("osm_data_current_to", "?")[:10],
                size=r["bytes"] // 2**20))
        print(tr("To add one, find it with ai-2 maps available <name> and build it with ai-2 maps build <path>."))
        if not maps.valhalla_available():
            print(tr("The routing engine is not installed: ai-2 install {package}").format(
                package=maps.VALHALLA_PACKAGE))
        return 0
    if args.maps_cmd == "available":
        found = maps.buildable(args.text)
        if not found:
            print(tr('No region on Geofabrik\'s list matches "{text}".').format(text=args.text))
            return 1
        have = {r["id"] for r in maps.installed()}
        width = max(len(r["path"]) for r in found)
        for r in found:
            mark = "  [" + tr("installed") + "]" if r["path"].rsplit("/", 1)[-1] in have else ""
            print(f"  {r['path']:<{width}}  {r['name']}{mark}")
        print(tr("Regions found: {count}. Each one is built on this computer from Geofabrik's OpenStreetMap "
                 "data: ai-2 maps build <path>").format(count=len(found)))
        print(tr("On a 2011 laptop with 4 GB of memory, Madrid (81 MB of map data) took four and a half minutes "
                 "and at most 805 MiB of memory, and Andalucía (199 MB) 15 minutes and 1,258 MiB."))
        print(tr("The time and the memory grow with the size of the map data."))
        return 0
    if args.maps_cmd == "remove":
        built_from = next((r["built_from"] for r in maps.installed() if r["id"] == args.region), None)
        try:
            path = maps.remove(args.region)
        except maps.MapError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        if built_from:
            print(tr("Removed {folder}. Build it again any time: ai-2 maps build {path}").format(
                folder=path, path=built_from))
        else:
            print(tr("Removed {folder}.").format(folder=path))
        return 0
    if args.maps_cmd == "build":
        try:
            region, _ = maps.build_target(args.path, args.country)
            print(tr("Building the map of {name} on this computer. It downloads the OpenStreetMap data and "
                     "then works for a long time: Andalucía took 15 minutes on a 2011 laptop.").format(
                         name=args.name or region["name"]), flush=True)
            path = maps.build(args.path, country=args.country, name=args.name,
                              say=lambda line: print("  " + line, flush=True), min_free_mib=args.min_free_mib)
        except maps.MapError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        man = next((r["manifest"] for r in maps.installed() if r["path"] == path), {})
        print(tr("Installed the map of {name} (data of {date}) at {folder}").format(
            name=man.get("name", args.path), date=man.get("osm_data_current_to", "?")[:10], folder=path))
        return _routing_engine_ready(maps)
    return 0


def _routing_engine_ready(maps) -> int:
    """After a region is installed: the routing engine, once, then the hint."""
    if not maps.valhalla_available():
        if not sys.stdin.isatty():
            print(tr("The routing engine is not installed: ai-2 install {package}").format(
                package=maps.VALHALLA_PACKAGE))
            return 0
        print(tr("Installing the routing engine, needed once for every map region:"))
        from . import software
        rc = software.install([maps.VALHALLA_PACKAGE], init_system=detect().init_system)
        if rc != 0:
            return rc
    print(tr('Ready: ai-2 route "from" "to"   (--bike, --car; on foot by default)'))
    return 0


def _ask_place(text, choices):
    from .maps import kind
    print(tr('"{name}" could be more than one place:').format(name=text))
    for i, p in enumerate(choices, 1):
        print(f"  {i}) {p.label()}  ({kind(p['cls'])})")
    while True:
        try:
            answer = input(tr("Which one? 1-{last} (Enter to stop): ").format(last=len(choices))).strip()
        except EOFError:
            print()
            return None
        if not answer:
            return None
        if answer.isdigit() and 1 <= int(answer) <= len(choices):
            return choices[int(answer) - 1]
        print("  " + tr("not a choice: {answer}").format(answer=answer))


def cmd_route(args) -> int:
    """A route between two places from the installed map regions, offline."""
    from . import maps
    try:
        route = maps.plan(args.origin, args.destination, args.mode,
                          ask=_ask_place if sys.stdin.isatty() and not args.json else None)
    except maps.MapError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    saved = None
    if not args.no_gpx:
        try:
            saved = maps.save_gpx(route, args.gpx)
        except OSError as exc:
            print("warning: " + tr("the GPX file could not be saved: {why}").format(why=exc), file=sys.stderr)
    picture = None
    if not args.no_picture:
        from . import routepicture
        try:
            # beside the GPX file and under its name, so the two are found together
            picture = routepicture.save(route, os.path.splitext(saved)[0] + ".svg" if saved
                                        else maps.route_file(route, "svg"))
        except (OSError, ValueError) as exc:
            print("warning: " + tr("the picture of the route could not be saved: {why}").format(why=exc),
                  file=sys.stderr)
    if args.json:
        out = {k: v for k, v in route.items() if k not in ("points", "towns")}
        out["gpx"] = saved
        out["picture"] = picture
        print(json.dumps(out, ensure_ascii=False, indent=1))
        return 0
    print(maps.render(route))
    if saved:
        print(tr("Saved as GPX (for a GPS or a map app): {path}").format(path=saved))
    if picture:
        print(tr("Picture of the route: {path}").format(path=picture))
    return 0


def cmd_install(args) -> int:
    """Install software by plain-language short name or by package name."""
    from . import software
    if args.list:
        print(software.render_catalog())
        return 0
    if args.gui:
        if software.open_gui():
            print("Opened Add/Remove Software.")
            return 0
        print("The graphical package manager is not installed on this computer. "
              "Add it with:  ai-2 install pamac\nInstalling here instead.\n")
    return software.install(args.what, init_system=detect().init_system)


def cmd_guide(args) -> int:
    """The guide for this installed computer: what it can do, how to add
    software, how to update, where to get help."""
    from . import guide
    _as_invoking_user()
    if args.place_desktop:
        written = guide.place_on_desktop(lang=args.lang)
        if written:
            print(f"Guide placed on the desktop: {written}")
        return 0
    path = guide.guide_path(args.lang)
    if path is None:
        print("The AI-2 guide is not installed on this computer "
              "(it belongs to the ai-2 package, in /usr/share/doc/ai2/).", file=sys.stderr)
        return 1
    if args.path:
        print(path)
        return 0
    if args.open and guide.open_in_editor(args.lang):
        print(f"Opened {path}")
        return 0
    print(guide.read(args.lang) or "")
    return 0


def cmd_wizard(args) -> int:
    from .wizard import Wizard
    try:
        if args.wait > 0:
            # The first-login window opens with the desktop and says so at once,
            # instead of staying blank while the desktop settles.
            print(tr("AI-2 setup is starting, please wait..."), flush=True)
            time.sleep(args.wait)
        return Wizard(yes=args.yes).go()
    except KeyboardInterrupt:
        print("\nStopped. Run  ai-2 wizard  any time to continue.")
        return 130


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="ai-2",
        description="AI-2 turns this PC into a local AI machine that fits what its hardware can actually do."
    )
    parser.add_argument("--version", action="version", version=f"AI-2 {__version__}")
    sub = parser.add_subparsers(dest="command", metavar="command")

    p_detect = sub.add_parser("detect", help="show detected hardware")
    p_detect.add_argument("--json", action="store_true")
    p_detect.set_defaults(func=cmd_detect)

    p_tier = sub.add_parser("tier", help="show the assigned capability tier")
    p_tier.set_defaults(func=cmd_tier)

    p_prof = sub.add_parser("profile", help="everything AI-2 knows about this machine, in one view")
    p_prof.add_argument("--json", action="store_true")
    p_prof.set_defaults(func=cmd_profile)

    p_init = sub.add_parser("init", help="plan (default) or apply system tuning for the tier")
    p_init.add_argument("--apply", action="store_true", help="execute the plan (root)")
    p_init.add_argument("--revert", action="store_true", help="undo a previous --apply: restore original files, disable the services it enabled (root)")
    p_init.add_argument("--tier", choices=["tiny", "light", "standard", "creator", "studio", "workstation"],
                        help="override the assigned tier")
    p_init.set_defaults(func=cmd_init)

    p_bench = sub.add_parser("benchmark", help="measure real inference speed and compute the AI Score")
    p_bench.add_argument("--json", action="store_true")
    p_bench.set_defaults(func=cmd_benchmark)

    p_rec = sub.add_parser("recommend", help="recommend a local model from the stored AI Score")
    p_rec.set_defaults(func=cmd_recommend)

    p_rt = sub.add_parser("runtime", help="manage the llama.cpp runtime for this CPU")
    rt_sub = p_rt.add_subparsers(dest="runtime_cmd", metavar="action")
    p_rt_i = rt_sub.add_parser("install", help="install the runtime package for this CPU class")
    p_rt_i.add_argument("--apply", action="store_true", help="really install (root)")
    p_rt_i.set_defaults(func=cmd_runtime_install)

    p_model = sub.add_parser("model", help="manage local models")
    m_sub = p_model.add_subparsers(dest="model_cmd", metavar="action")
    p_m_pull = m_sub.add_parser("pull", help="download the recommended model (or a named one)")
    p_m_pull.add_argument("model", nargs="?", help="catalog id, e.g. qwen2.5-0.5b")
    p_m_pull.add_argument("--force", action="store_true", help="download even if the disk-space check fails")
    p_m_pull.set_defaults(func=cmd_model_pull)
    p_m_list = m_sub.add_parser("list", help="models on this computer and in the catalog")
    p_m_list.add_argument("--json", action="store_true")
    p_m_list.set_defaults(func=cmd_model_list)
    p_m_rm = m_sub.add_parser("rm", help="delete a downloaded model to free disk space")
    p_m_rm.add_argument("model", help="catalog id")
    p_m_rm.set_defaults(func=cmd_model_rm)
    p_m_ver = m_sub.add_parser("verify", help="check downloaded models against the catalog checksums")
    p_m_ver.add_argument("model", nargs="?", help="catalog id (default: all)")
    p_m_ver.set_defaults(func=cmd_model_verify)

    p_serve = sub.add_parser("serve", help="run llama-server on demand with the recommended model")
    p_serve.add_argument("-m", "--model", nargs="?", const=PICK_MODEL,
                         help="catalog id (default: the recommended model); with no value, choose from a list")
    p_serve.add_argument("--host", default="127.0.0.1")
    p_serve.add_argument("--port", type=int, default=8080)
    p_serve.add_argument("--ctx", type=int, default=None, help="context size (default: the tier's, else 2048)")
    p_serve.add_argument("--idle-timeout", type=int, default=None,
                         help="stop after this many idle seconds (default: the tier's, else 600; 0 = keep running)")
    p_serve.add_argument("--api-key", help="require this bearer token from clients (needed to bind off localhost; also AI2_API_KEY)")
    p_serve.add_argument("--insecure", action="store_true", help="allow a non-localhost --host without an API key")
    p_serve.set_defaults(func=cmd_serve)

    p_chat = sub.add_parser("chat", help="chat with the local AI: in the AI-2 Gopher app when installed, otherwise the browser page; --terminal for the lightest client")
    p_chat.add_argument("--terminal", action="store_true",
                        help="chat in this terminal instead of the app (minimal memory, works over SSH)")
    p_chat.add_argument("-m", "--model", nargs="?", const=PICK_MODEL,
                         help="catalog id (default: the recommended model); with no value, choose from a list")
    p_chat.add_argument("--port", type=int, default=8080)
    p_chat.add_argument("--idle-timeout", type=int, default=None,
                        help="stop the AI after this many idle seconds (default: the tier's, else 600; a chat page left open does not count as use)")
    p_chat.add_argument("--wait", type=int, default=180, help="seconds to wait for the server to come up")
    p_chat.add_argument("--browser", action="store_true", help="the browser chat page even when the AI-2 Gopher app is installed")
    p_chat.add_argument("--no-browser", action="store_true", help="do not open the browser, just print the address")
    p_chat.add_argument("--speak", action="store_true",
                        help="speak the answers aloud through speech-dispatcher (with --terminal)")
    p_chat.add_argument("--stream", action="store_true",
                        help="terminal chat prints token by token instead of whole sentences (also AI2_CHAT_STREAM=1)")
    p_chat_where = p_chat.add_mutually_exclusive_group()
    p_chat_where.add_argument("--remote", action="store_true",
                        help="talk to the remote AI set with 'ai-2 remote set' instead of this computer's own")
    p_chat_where.add_argument("--local", action="store_true",
                        help="this computer's own AI even when the remote is the default")
    p_chat.set_defaults(func=cmd_chat)

    p_remote = sub.add_parser("remote", help="a bigger AI on another computer or an API provider, for chat --remote")
    r_sub = p_remote.add_subparsers(dest="remote_cmd", metavar="action")
    p_r_set = r_sub.add_parser("set", help="save the address (and key) of the remote AI")
    p_r_set.add_argument("url", help="host:8080 (another computer running ai-2 serve, plain HTTP) or a "
                                     "provider's base URL (HTTPS unless you write http:// yourself)")
    p_r_set.add_argument("--api-key", help="bearer token; prefer --api-key-stdin to keep it out of the shell history")
    p_r_set.add_argument("--api-key-stdin", action="store_true", help="read the API key from the first line of stdin")
    p_r_set.add_argument("--model", help="model name the remote expects (needed by API providers)")
    p_r_set.add_argument("--default", action="store_true", help="make ai-2 chat use it unless --local is given")
    p_r_set.set_defaults(func=cmd_remote)
    r_sub.add_parser("show", help="what is configured").set_defaults(func=cmd_remote)
    r_sub.add_parser("test", help="reach it and list its models").set_defaults(func=cmd_remote)
    p_r_def = r_sub.add_parser("default", help="on: ai-2 chat and ai-2 doc ask use the remote; off: only with --remote")
    p_r_def.add_argument("state", choices=["on", "off"])
    p_r_def.set_defaults(func=cmd_remote)
    r_sub.add_parser("clear", help="forget the remote AI and its key").set_defaults(func=cmd_remote)

    p_wf = sub.add_parser("workflow", help="what this computer can be used for (chat, translation, documents), honestly gated by the AI Score")
    wf_sub = p_wf.add_subparsers(dest="workflow_cmd", metavar="action")
    wf_sub.add_parser("list", help="every workflow and whether it works here").set_defaults(func=cmd_workflow)
    p_wf_info = wf_sub.add_parser("info", help="what a workflow needs and how to use it")
    p_wf_info.add_argument("name")
    p_wf_info.set_defaults(func=cmd_workflow)
    p_wf_inst = wf_sub.add_parser("install", help="download its models; packages are printed as a pacman line, not installed")
    p_wf_inst.add_argument("name")
    p_wf_inst.set_defaults(func=cmd_workflow)
    wf_sub.add_parser("status", help="workflows ready on this computer").set_defaults(func=cmd_workflow)
    p_wf.set_defaults(func=cmd_workflow)

    p_tr = sub.add_parser("transcribe", help="speech to text: a recording, a voice note or a video's audio into FILE.txt (whisper.cpp)")
    p_tr.add_argument("file")
    p_tr.add_argument("-l", "--lang", default="auto", help="language code (es, en, de, ...); default: detected")
    p_tr.add_argument("-m", "--model", help="tiny, base or small (default: tiny on the Tiny tier, otherwise base; slower is better)")
    p_tr.add_argument("-o", "--output", help="text file to write (default: FILE.txt next to the input)")
    p_tr.set_defaults(func=cmd_transcribe)

    p_docs = sub.add_parser("doc", help="ask the AI about your own documents: index PDFs, text or scans, then ask")
    d_sub = p_docs.add_subparsers(dest="doc_cmd", metavar="action")
    p_d_index = d_sub.add_parser("index", help="read files into the index (text, PDF, DOCX, images through OCR)")
    p_d_index.add_argument("files", nargs="+", help="files to add (a file of the same name replaces the old one)")
    p_d_index.add_argument("--force", action="store_true", help="rebuild even an unchanged document")
    p_d_index.add_argument("--lang", default="eng", help="OCR language for scans, a tesseract code: eng, spa, deu")
    p_d_index.add_argument("--in", dest="collection", metavar="NAME",
                           help="the collection to add them to (default: documents); a new name starts a new one")
    p_d_index.add_argument("--embedder", metavar="ID",
                           help="embedding model for a NEW collection (default: the best that fits this "
                                "machine's RAM); a collection keeps the model it was built with. Use "
                                "nomic-embed-text-v1.5 for an English knowledge pack: it is 85 MB against the "
                                "multilingual model's 345 MB, and it ships on the AI-2 image")
    p_d_index.add_argument("--wait", type=int, default=180, help="seconds to wait for the embedding server")
    p_d_index.set_defaults(func=cmd_doc)
    p_d_ask = d_sub.add_parser("ask", help="ask a question; the closest parts of your documents go to the AI with it")
    p_d_ask.add_argument("question", nargs="+")
    p_d_ask.add_argument("-m", "--model", help="catalog id of the chat model that answers (default: the largest on disk that fits RAM and is fast enough by the AI Score)")
    p_d_ask.add_argument("--top", type=int, default=3, help="how many parts to hand the AI (default 3)")
    p_d_ask.add_argument("--doc", help="search only this document (name as in ai-2 doc list)")
    p_d_ask.add_argument("--in", dest="collection", metavar="NAME", help="only this collection (ai-2 doc list shows them)")
    p_d_ask_where = p_d_ask.add_mutually_exclusive_group()
    p_d_ask_where.add_argument("--remote", action="store_true", help="answer with the remote AI (ai-2 remote); the excerpts leave this computer")
    p_d_ask_where.add_argument("--local", action="store_true", help="answer with this computer's own AI even when the remote AI is the default")
    p_d_ask.add_argument("--stream", action="store_true", help="print token by token instead of whole sentences")
    p_d_ask.add_argument("--port", type=int, default=8080, help="the chat server's port")
    p_d_ask.add_argument("--wait", type=int, default=180, help="seconds to wait for a server to come up")
    p_d_ask.set_defaults(func=cmd_doc)
    p_d_search = d_sub.add_parser("search", help="show the parts of your documents closest to a question, with their pages; no chat model")
    p_d_search.add_argument("question", nargs="*", help="the question; with none, it asks for one and keeps asking")
    p_d_search.add_argument("--top", type=int, default=3, help="how many parts to show (default 3)")
    p_d_search.add_argument("--doc", help="search only this document (name as in ai-2 doc list)")
    p_d_search.add_argument("--in", dest="collection", metavar="NAME", help="only this collection (ai-2 doc list shows them)")
    p_d_search.add_argument("--wait", type=int, default=180, help="seconds to wait for the embedding server")
    p_d_search.set_defaults(func=cmd_doc)
    d_sub.add_parser("list", help="the documents in the index, by collection").set_defaults(func=cmd_doc)
    p_d_forget = d_sub.add_parser("forget", help="remove a document from the index (or --all of a collection)")
    p_d_forget.add_argument("name", nargs="?")
    p_d_forget.add_argument("--all", action="store_true",
                            help="remove every document of the collection and the collection itself (default: documents)")
    p_d_forget.add_argument("--in", dest="collection", metavar="NAME", help="the collection the document is in")
    p_d_forget.set_defaults(func=cmd_doc)
    p_kn = sub.add_parser("knowledge", help="Knowledge Packs: install one, or make one from your own documents",
                          epilog="The community catalog, where every pack is listed with its download and where "
                                 "you share one you made:  https://github.com/ProWoos-Devs/ai2-knowledge")
    kn_sub = p_kn.add_subparsers(dest="knowledge_cmd", metavar="action")
    kn_sub.add_parser("manage", help="open the desktop Knowledge Packs window").set_defaults(func=cmd_knowledge)
    kn_sub.add_parser("create", help="create a private Knowledge Pack in a window").set_defaults(func=cmd_knowledge)
    p_kn_avail = kn_sub.add_parser("available", help="the Knowledge Packs of the community catalog this AI-2 can fetch by name")
    p_kn_avail.add_argument("term", nargs="?", help="only those whose name or title contains this")
    p_kn_avail.set_defaults(func=cmd_knowledge)
    p_kn_browse = kn_sub.add_parser("browse", help="see the Knowledge Packs with what is in each, pick by number, install or "
                                                   "update (the Knowledge Packs menu entry)")
    p_kn_browse.add_argument("--window", action="store_true", help="open it in its own terminal window (what the menu entry uses)")
    p_kn_browse.set_defaults(func=cmd_knowledge)
    p_kn_upd = kn_sub.add_parser("update", help="bring installed Knowledge Packs up to the newest version the catalog knows")
    p_kn_upd.add_argument("ids", nargs="*", metavar="ID", help="only these (default: every pack with a newer version)")
    p_kn_upd.set_defaults(func=cmd_knowledge)
    p_kn_inst = kn_sub.add_parser("install", help="install a pack: a .ai2pack file, or a name from ai-2 knowledge available")
    p_kn_inst.add_argument("file", metavar="FILE-OR-ID", nargs="+", help="one or several")
    p_kn_inst.add_argument("--as", dest="as_name", metavar="NAME", help="collection name (default: the pack's id)")
    p_kn_inst.add_argument("--force", action="store_true",
                           help="install even when the file is an older revision than the installed pack")
    p_kn_inst.set_defaults(func=cmd_knowledge)
    kn_sub.add_parser("list", help="the Knowledge Packs installed here").set_defaults(func=cmd_knowledge)
    p_kn_rm = kn_sub.add_parser("remove", help="remove an installed knowledge pack")
    p_kn_rm.add_argument("name")
    p_kn_rm.set_defaults(func=cmd_knowledge)
    p_kn_exp = kn_sub.add_parser("export", help="make a knowledge pack from one of your collections (document paths left out)")
    p_kn_exp.add_argument("name", help="the collection (ai-2 doc list)")
    p_kn_exp.add_argument("-o", "--output", help="file to write (default: ID.ai2pack here)")
    p_kn_exp.add_argument("--manifest", help="YAML with id, version, title, languages, license, attribution, modified, sources")
    p_kn_exp.set_defaults(func=cmd_knowledge)
    p_kn.set_defaults(func=cmd_knowledge)

    p_go = sub.add_parser("gopher", help="serve the Knowledge Packs over Gopher for other machines on the network")
    p_go.add_argument("--host", default="127.0.0.1", help="address to listen on (0.0.0.0 shares it with the network)")
    p_go.add_argument("--port", type=int, default=gopher.PORT, help=f"port (default {gopher.PORT})")
    p_go.add_argument("--all", action="store_true", help="serve your own indexed documents too, not only Knowledge Packs")
    p_go.add_argument("--advertise", help="host name to put in the menu links (default: this host)")
    p_go.add_argument("--workers", type=int, default=gopher.WORKERS, metavar="N",
                      help=f"how many questions to answer at once (default {gopher.WORKERS}; a search "
                           "costs seconds of a core on an old machine, so more is rarely better)")
    p_go.add_argument("--wait", type=int, default=180, help="seconds to wait for the embedding server")
    p_go.add_argument("--for-chat", action="store_true", help=argparse.SUPPRESS)   # started by `ai-2 chat`
    p_go.set_defaults(func=cmd_gopher)

    p_sh = sub.add_parser("share", help="share the Knowledge Packs as web pages with phones and computers on the network")
    p_sh.add_argument("--host", metavar="ADDRESS", help="this computer's address on the network to share on "
                      "(default: found by itself when there is only one)")
    p_sh.add_argument("--port", type=int, default=7080, help="port (default 7080)")
    p_sh.add_argument("--wait", type=int, default=180, help="seconds to wait for the search model")
    p_sh.set_defaults(func=cmd_share)

    p_docs.set_defaults(func=cmd_doc)

    p_doc = sub.add_parser("doctor", help="check that the engine, model, tuning and services are in order")
    p_doc.set_defaults(func=cmd_doctor)

    p_owner = sub.add_parser("owner-setup", help="on a computer installed for someone else: the owner's name, "
                                                 "login and password at the first boot (root)")
    p_owner.add_argument("--prepare", action="store_true", help="inside the target during the install: leave the first boot asking")
    p_owner.add_argument("--no-reboot", action="store_true", help=argparse.SUPPRESS)
    p_owner.set_defaults(func=cmd_owner_setup)

    p_crash = sub.add_parser("crashes", help="programs that stopped unexpectedly in the last 7 days, and what to do")
    p_crash.set_defaults(func=cmd_crashes)

    p_rep = sub.add_parser("report", help="write a bug-report file with hardware, checks and logs")
    p_rep.add_argument("-o", "--output", help="file to write (default ~/ai2-report.txt)")
    p_rep.set_defaults(func=cmd_report)

    p_stop = sub.add_parser("stop", help="stop the running local AI server and free its memory")
    p_stop.set_defaults(func=cmd_stop)

    p_wiz = sub.add_parser("wizard", help="guided setup: scan, tune, measure, pick and download a model")
    p_wiz.add_argument("--yes", action="store_true", help="unattended: take the default answer everywhere")
    p_wiz.add_argument("--wait", type=float, default=0, metavar="SECONDS",
                       help="say the setup is starting, wait this long, then start (used at first login)")
    p_wiz.set_defaults(func=cmd_wizard)

    p_upd = sub.add_parser("update-check", help="check for pending system updates (cached; notifies the desktop with --notify)")
    p_upd.add_argument("--notify", action="store_true", help="send a desktop notification when updates are pending")
    p_upd.add_argument("--max-age", type=float, default=0, metavar="HOURS",
                       help="reuse a cached result younger than this many hours (0 = always check)")
    p_upd.add_argument("--every", type=float, default=0, metavar="HOURS",
                       help="keep checking every this many hours for the life of the session (the desktop autostart does; later rounds notify only when a fresh check finds something)")
    p_upd.set_defaults(func=cmd_update_check)

    p_a11y = sub.add_parser("accessibility",
                            help="screen-reader status, or set up Orca and spoken chat for this user")
    p_a11y.add_argument("action", nargs="?", choices=["setup"],
                        help="setup = install the reader stack (sudo asks once) and wire Orca autostart, the assistive-technologies flag and the Super+Alt+S shortcut for the current user")
    p_a11y.set_defaults(func=cmd_accessibility)

    p_up = sub.add_parser("update", help="update AI-2, the AI engine and the whole system (one command, rolling release)")
    p_up.add_argument("--gui", action="store_true",
                      help="open the graphical Add/Remove Software on its updates page instead")
    p_up.set_defaults(func=cmd_update)
    p_mig = sub.add_parser("migrate", help="finish an update for this account: run the per-user migrations "
                           "still pending (ai-2 update and every login do this too)")
    p_mig.add_argument("--pending", action="store_true", help="only list what is pending (exit 0 when there is something)")
    p_mig.add_argument("--quiet", action="store_true",
                       help="nothing on the terminal; what ran is recorded in ~/.local/state/ai2/migrate.log")
    p_mig.set_defaults(func=cmd_migrate)

    p_maps = sub.add_parser("maps", help="map regions for offline routes between places (ai-2 route)")
    maps_sub = p_maps.add_subparsers(dest="maps_cmd", required=True)
    maps_sub.add_parser("list", help="the map regions installed on this computer").set_defaults(func=cmd_maps)
    p_maps_av = maps_sub.add_parser("available", help="the regions ai-2 maps build can build, from Geofabrik's list")
    p_maps_av.add_argument("text", nargs="?", default="", help="only those whose path or name holds this, e.g. spain")
    p_maps_av.set_defaults(func=cmd_maps)
    p_maps_build = maps_sub.add_parser(
        "build", help="build a map region on this computer from OpenStreetMap data, "
                      "by its path on Geofabrik (europe/spain/madrid)")
    p_maps_build.add_argument("path", help="the region's path, as ai-2 route names it for a place no region covers")
    p_maps_build.add_argument("--country", help="two-letter country whose place names go with it "
                                                "(needed only for a region across countries)")
    p_maps_build.add_argument("--name", help="the name to show (default: Geofabrik's)")
    p_maps_build.add_argument("--min-free-mib", type=int, default=700,
                              help="stop the build when available memory falls under this (default 700)")
    p_maps_build.set_defaults(func=cmd_maps)
    p_maps_rm = maps_sub.add_parser("remove", help="delete an installed map region")
    p_maps_rm.add_argument("region")
    p_maps_rm.set_defaults(func=cmd_maps)

    p_route = sub.add_parser("route", help="a route between two places, offline: distance, time and turns, saved as GPX")
    p_route.add_argument("origin", help='a place name ("Vivar del Cid", "Treviño, Burgos") or "lat,lon"')
    p_route.add_argument("destination")
    mode = p_route.add_mutually_exclusive_group()
    for m, words in (("foot", "on foot (the default)"), ("bike", "by bicycle"), ("car", "by car")):
        mode.add_argument(f"--{m}", dest="mode", action="store_const", const=m, help=words)
    p_route.set_defaults(mode="foot")
    p_route.add_argument("--gpx", metavar="FILE", help="where to save the route (default: ~/.local/share/ai2/routes/)")
    p_route.add_argument("--no-gpx", action="store_true", help="do not save a GPX file")
    p_route.add_argument("--no-picture", action="store_true", help="do not save a picture of the route")
    p_route.add_argument("--json", action="store_true", help="print the route as JSON")
    p_route.set_defaults(func=cmd_route)

    p_inst = sub.add_parser("install", help="install software AI-2 leaves out (office, printing, media, ...) or any package")
    p_inst.add_argument("what", nargs="*", help="short names from 'ai-2 install --list', or package names")
    p_inst.add_argument("--list", action="store_true", help="show the short names and what they install")
    p_inst.add_argument("--gui", action="store_true",
                        help="open the graphical Add/Remove Software instead")
    p_inst.set_defaults(func=cmd_install)

    p_guide = sub.add_parser("guide", help="the AI-2 guide for this computer: what it does, adding software, updating")
    p_guide.add_argument("--lang", choices=sorted(LANGUAGE_INFO),
                         help="guide language (default: the system language)")
    p_guide.add_argument("--open", action="store_true", help="open it in the desktop text editor")
    p_guide.add_argument("--path", action="store_true", help="print the file path only")
    p_guide.add_argument("--place-desktop", action="store_true",
                         help="copy it to the desktop once (what the first login does)")
    p_guide.set_defaults(func=cmd_guide)

    p_logo = sub.add_parser("logo", help="print the AI-2 logo")
    p_logo.set_defaults(func=cmd_logo)

    p_about = sub.add_parser("about", help="the AI-2 version, the system it is based on, the AI Score, website and license")
    p_about.add_argument("--wait", action="store_true", help="wait for Enter before exiting")
    p_about.add_argument("--window", action="store_true", help="open it in its own terminal window (what the menu entry uses)")
    p_about.set_defaults(func=cmd_about)

    args = parser.parse_args(argv)
    if not hasattr(args, "func"):
        # `ai-2`, `ai-2 model`, `ai-2 runtime` with nothing after it: list what
        # is available instead of argparse's "arguments are required" error.
        {None: parser, "model": p_model, "runtime": p_rt, "remote": p_remote}[args.command].print_help()
        return 0
    from . import lineedit
    lineedit.enable()       # arrow keys at every prompt, whichever command asks
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
