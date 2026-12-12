"""Command-line entry point for the Autonomous Computer Operator.

Usage:
    python main.py doctor                    check environment, displays and permissions
    python main.py screenshot [--out FILE]   capture the screen
    python main.py analyze [--annotate F]    OCR + shapes (+ accessibility with --ax) on the screen
    python main.py find "text" [--exact]     where would click_text click? (never clicks)
    python main.py browse URL                open a page in the automated browser and show what the operator sees
    python main.py llm-check                 verify the configured language model works
    python main.py plan "goal"               show how the model would break a goal into steps
    python main.py agent "goal"              let the model operate the computer toward a goal
    python main.py run TASK.json             execute a task file (see examples/)
    python main.py stop                      emergency-stop a running task (from another terminal)
    python main.py reset-stop                clear a previous emergency stop
"""

from __future__ import annotations

import argparse
import asyncio
import dataclasses
import importlib
import os
import shutil
import signal
import sys
from pathlib import Path

from config.settings import KEY_ENV, Settings
from core.bootstrap import build_system
from core.errors import OperatorError
from core.logging_setup import setup_logging
from core.task_manager import Task, TaskStatus
from security.approval_manager import cli_approval_handler

EXIT_OK, EXIT_FAILED, EXIT_BAD_INPUT, EXIT_STOPPED, EXIT_NEEDS_INPUT = 0, 1, 2, 3, 4


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="operator", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--config", help="path to a YAML config file")
    parser.add_argument("--backend", choices=["auto", "mock", "pyautogui"],
                        help="override the configured backend (use 'mock' for a dry run)")
    parser.add_argument("--provider", choices=["none", "ollama", "anthropic", "openai"],
                        help="override llm_provider for this run")
    parser.add_argument("--model", help="override llm_model for this run")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("doctor", help="check environment, displays and permissions")
    shot = sub.add_parser("screenshot", help="capture the screen")
    shot.add_argument("--out", help="copy the PNG to this path")
    shot.add_argument("--display", type=int, help="display index (default from config)")
    ana = sub.add_parser("analyze", help="understand the current screen (OCR, shapes, accessibility)")
    ana.add_argument("--annotate", metavar="PNG", help="save the screenshot with every element boxed")
    ana.add_argument("--json", action="store_true", help="print the full result as JSON")
    ana.add_argument("--ax", action="store_true", help="also read the macOS accessibility tree")
    find = sub.add_parser("find", help="locate text on screen without clicking")
    find.add_argument("text")
    find.add_argument("--exact", action="store_true", help="no fuzzy matching")
    find.add_argument("--annotate", metavar="PNG", help="save the screenshot with the matches highlighted")
    find.add_argument("--ax", action="store_true", help="also read the macOS accessibility tree")
    browse = sub.add_parser("browse", help="open a page and show its interactive elements (nothing is clicked)")
    browse.add_argument("url")
    browse.add_argument("--headless", action="store_true", help="do not show the browser window")
    browse.add_argument("--screenshot", metavar="PNG", help="also save a screenshot of the page")
    sub.add_parser("llm-check", help="verify the language model configuration")
    plan = sub.add_parser("plan", help="show a plan for a goal (no actions are taken)")
    plan.add_argument("goal")
    plan.add_argument("--no-screen", action="store_true", help="plan without looking at the screen")
    agent = sub.add_parser("agent", help="let the language model operate the computer toward a goal")
    agent.add_argument("goal")
    agent.add_argument("--max-steps", type=int, help="override agent_max_steps")
    run = sub.add_parser("run", help="execute a task file")
    run.add_argument("task_file")
    sub.add_parser("stop", help="trigger the emergency stop via the stop file")
    sub.add_parser("reset-stop", help="clear the emergency stop")
    return parser


def _doctor(settings: Settings) -> int:
    problems = 0

    def line(level: str, msg: str) -> None:
        print(f"[{level:^4}] {msg}")

    line("OK" if sys.version_info >= (3, 11) else "WARN", f"Python {sys.version.split()[0]} (3.11+ required)")
    for module, pip_name in [("PIL", "Pillow"), ("yaml", "PyYAML"), ("pyautogui", "pyautogui"),
                             ("pyperclip", "pyperclip")]:
        try:
            importlib.import_module(module)
            line("OK", f"import {module}")
        except Exception as exc:  # noqa: BLE001
            needed = settings.backend != "mock" or module in {"PIL", "yaml"}
            line("FAIL" if needed else "WARN", f"cannot import {module} ({exc}); pip install {pip_name}")
            problems += needed
    for module, pip_name in [("cv2", "opencv-python-headless"), ("numpy", "numpy"), ("pytesseract", "pytesseract")]:
        try:
            importlib.import_module(module)
            line("OK", f"import {module}")
        except Exception as exc:  # noqa: BLE001
            line("FAIL", f"cannot import {module} ({exc}); pip install {pip_name}")
            problems += 1
    try:
        system = build_system(settings)
    except OperatorError as exc:
        line("FAIL", f"backend: {exc}")
        return EXIT_FAILED
    try:
        line("OK", f"OCR engine: {system.analyzer.ocr.name} (language {settings.ocr_language})")
    except OperatorError as exc:
        line("FAIL", f"OCR: {exc}")
        problems += 1
    backend = system.backend
    line("OK", f"backend: {backend.name}")
    for issue in backend.check_permissions():
        line("FAIL", f"{issue.name}: {issue.message} Fix: {issue.fix}")
        problems += 1
    try:
        for d in backend.displays():
            line("OK", f"display {d.index}: {d.width}x{d.height} points, scale {d.scale}"
                       + (" (primary)" if d.primary else ""))
    except Exception as exc:  # noqa: BLE001
        line("FAIL", f"cannot read displays: {exc}")
        problems += 1
    window = backend.active_window()
    line("OK" if window else "WARN",
         f"frontmost app: {window.app_name!r}" if window else
         "frontmost app unavailable (allowed_apps cannot be enforced on this platform yet)")
    try:
        settings.logs_dir.mkdir(parents=True, exist_ok=True)
        probe = settings.logs_dir / ".write_test"
        probe.write_text("ok")
        probe.unlink()
        line("OK", f"logs directory writable: {settings.logs_dir}")
    except OSError as exc:
        line("FAIL", f"logs directory not writable: {exc}")
        problems += 1
    try:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as pw:
            exe = Path(pw.chromium.executable_path)
        if exe.exists():
            line("OK", "web browser automation: Playwright Chromium is installed")
        else:
            line("WARN", "web browser automation: the browser is not installed (only needed for browser_* actions): "
                         "python -m playwright install chromium")
    except Exception as exc:  # noqa: BLE001
        line("WARN", f"web browser automation unavailable ({str(exc).splitlines()[0][:80]}): pip install playwright")
    if settings.allowed_directories:
        line("OK", f"file actions enabled for {len(settings.allowed_directories)} folder(s): {', '.join(settings.allowed_directories)}")
    else:
        line("OK", "file actions are off (set allowed_directories to enable list_dir / make_folder / move_path / open_path)")
    if settings.llm_provider == "none":
        line("OK", "language model: not configured (plan/agent disabled; nothing is sent anywhere)")
    else:
        try:
            from intelligence.llm_client import create_llm_client

            line("OK", f"language model: {create_llm_client(settings).check(deep=False)}")
        except OperatorError as exc:
            line("FAIL", f"language model: {exc}")
            problems += 1
    if settings.stop_file.exists():
        line("WARN", f"stop file present ({settings.stop_file}); run `python main.py reset-stop`")
    print("\nAll checks passed." if not problems else f"\n{problems} problem(s) found.")
    return EXIT_OK if not problems else EXIT_FAILED


def _screenshot(settings: Settings, out: str | None, display: int | None) -> int:
    system = build_system(settings)
    shot = system.screenshots.capture(display, save=True, label="cli")
    assert shot.path is not None
    if out:
        shutil.copyfile(shot.path, out)
    print(f"Saved {shot.image.width}x{shot.image.height}px screenshot "
          f"(scale {shot.scale_x:.2f}) to {out or shot.path}")
    return EXIT_OK


def _analyze(settings: Settings, args: argparse.Namespace) -> int:
    import json as jsonlib

    from perception.annotate import annotate

    if args.ax:
        settings.use_accessibility = True
    system = build_system(settings)
    analysis = system.analyzer.analyze()
    if args.annotate:
        annotate(analysis).save(args.annotate)
    if args.json:
        print(jsonlib.dumps(analysis.to_dict(), indent=2, ensure_ascii=False))
    else:
        shot = analysis.screenshot
        print(f"{shot.image.width}x{shot.image.height}px (scale {shot.scale_x:.2f}) analysed in "
              f"{analysis.duration_ms:.0f} ms; sources: {', '.join(analysis.sources)}; "
              f"OCR engine: {system.analyzer.ocr.name}")
        for note in analysis.notes:
            print(f"  note: {note}")
        for e in analysis.elements:
            print(f"  {e.id:<5} {e.kind:<11} {e.source:<13} {e.confidence:.2f}  "
                  f"center={e.center}  {e.label[:60]!r}")
        hint = system.analyzer.loading_hint(analysis)
        dialog = system.analyzer.find_dialog(analysis)
        if hint:
            print(f"  hint: text suggests loading ({hint!r})")
        if dialog:
            print(f"  hint: possible dialog at {dialog.bbox} with buttons {list(dialog.buttons)}")
    if args.annotate:
        print(f"Annotated screenshot: {args.annotate} (green=accessibility, red=OCR, blue=shapes)")
    return EXIT_OK


def _find(settings: Settings, args: argparse.Namespace) -> int:
    from perception.annotate import annotate

    if args.ax:
        settings.use_accessibility = True
    system = build_system(settings)
    analysis = system.analyzer.analyze()
    matches = system.analyzer.find_text(args.text, args.exact, analysis=analysis)
    if args.annotate:
        annotate(analysis, matches).save(args.annotate)
    if not matches:
        print(f"{args.text!r}: no match")
        return EXIT_FAILED
    for i, m in enumerate(matches, start=1):
        print(f"  #{i} {m.kind:<9} {m.source:<13} conf={m.confidence:.2f} click at {m.center}  {m.label!r}")
    best = matches[0].confidence
    tied = [m for m in matches if m.confidence >= best - 0.05]
    print("click_text would click the match above" if len(tied) == 1 else
          f"click_text would REFUSE: {len(tied)} equally good matches; add \"nth\"")
    return EXIT_OK


def _llm_client(settings: Settings):
    """Create the configured model client and print what will be sent where."""
    from urllib.parse import urlparse

    from intelligence.llm_client import LOOPBACK, create_llm_client

    client = create_llm_client(settings)
    host = urlparse(client.base_url).hostname or ""
    print(f"Language model: {client.provider}/{client.model}")
    if host not in LOOPBACK:
        sent = "text read from your screen" + (" and screenshots" if settings.llm_use_vision else "")
        print(f"Note: {sent} is sent to {host} (secrets are pattern-scrubbed from text, not from images).")
    return client


def _browse(settings: Settings, args: argparse.Namespace) -> int:
    from intelligence.reasoning import build_page_observation_text

    system = build_system(settings)
    if args.headless:
        system.browser.headless = True
    try:
        opened = system.browser.goto(args.url)
        page = system.browser.observe(settings.agent_max_elements)
        print(f"Opened {opened['url']} ({opened['title']!r}, HTTP {opened['status']})")
        print(build_page_observation_text(page, settings.agent_max_elements))
        if args.screenshot:
            saved = system.browser.screenshot("browse")["path"]
            shutil.copyfile(saved, args.screenshot)
            print(f"Screenshot: {args.screenshot}")
    finally:
        system.browser.close()
    return EXIT_OK


def _llm_check(settings: Settings) -> int:
    from intelligence.llm_client import create_llm_client

    client = create_llm_client(settings)
    print(client.check())
    return EXIT_OK


def _plan(settings: Settings, args: argparse.Namespace) -> int:
    from core.planner import Planner
    from intelligence.reasoning import build_observation_text

    client = _llm_client(settings)
    observation = ""
    if not args.no_screen:
        system = build_system(settings)
        analysis = system.analyzer.analyze()
        observation = build_observation_text(analysis, system.controller.windows.active_window(), settings.agent_max_elements)
    plan, calls = Planner(client).plan(args.goal, observation)
    print(f"Plan ({calls} model call(s); nothing was executed):")
    print(plan.render())
    return EXIT_OK


async def _agent(settings: Settings, goal: str) -> int:
    from core.agent import build_agent

    system = build_system(settings, approval_handler=cli_approval_handler)
    if system.stop.is_set:
        print(f"Emergency stop is active ({system.stop.reason}). "
              "Run `python main.py reset-stop` first.", file=sys.stderr)
        return EXIT_STOPPED
    client = _llm_client(settings)
    agent = build_agent(system, client)
    try:
        asyncio.get_running_loop().add_signal_handler(signal.SIGINT, lambda: system.stop.trigger("Ctrl+C"))
    except (NotImplementedError, RuntimeError, ValueError):
        pass
    try:
        return await _agent_run(settings, system, agent, goal)
    finally:
        system.browser.close()


async def _agent_run(settings: Settings, system, agent, goal: str) -> int:
    print(f"Agent goal: {goal}\n(limits: {settings.agent_max_steps} steps, {settings.agent_max_llm_calls} model calls; "
          "Ctrl+C stops it; risky actions ask you first)")
    result = await agent.run(goal)
    if result.plan:
        print("\nPlan:\n" + result.plan.render())
    print()
    for st in result.steps:
        extra = f" - {st.detail}" if st.detail else ""
        check = {True: " [expectation met]", False: " [expectation NOT met]", None: ""}[st.expectation]
        print(f"  {st.index:>2}. {st.outcome:<8} {st.action}{check}{extra}")
        if st.thought:
            print(f"      why: {st.thought[:160]}")
    print(f"\nResult: {result.status}: {result.message}")
    print(f"({len(result.steps)} step(s), {result.llm_calls} model call(s), {result.duration_ms / 1000:.1f}s) "
          f"Audit log: {settings.audit_log_path}")
    return {"done": EXIT_OK, "stopped": EXIT_STOPPED, "needs_input": EXIT_NEEDS_INPUT}.get(result.status, EXIT_FAILED)


async def _run(settings: Settings, task_file: str) -> int:
    task = Task.from_file(task_file)
    system = build_system(settings, approval_handler=cli_approval_handler)
    if system.stop.is_set:
        print(f"Emergency stop is active ({system.stop.reason}). "
              "Run `python main.py reset-stop` first.", file=sys.stderr)
        return EXIT_STOPPED
    try:
        asyncio.get_running_loop().add_signal_handler(
            signal.SIGINT, lambda: system.stop.trigger("Ctrl+C"))
    except (NotImplementedError, RuntimeError, ValueError):
        pass
    print(f"Running task {task.id}: {task.goal or '(no goal)'} [{len(task.steps)} steps, "
          f"backend={system.backend.name}]")
    try:
        await system.orchestrator.run_task(task)
    finally:
        system.browser.close()
    for i, step in enumerate(task.steps, start=1):
        extra = f" - {step.error}" if step.error else ""
        print(f"  {i:>2}. {step.status.value:<22} {step.action.summary()}{extra}")
    print(f"Task {task.status.value}" + (f": {task.error}" if task.error else ""))
    print(f"Audit log: {settings.audit_log_path}")
    return {TaskStatus.COMPLETED: EXIT_OK, TaskStatus.STOPPED: EXIT_STOPPED}.get(task.status, EXIT_FAILED)


def main(argv: list[str] | None = None) -> int:
    """CLI entry point; returns the process exit code."""
    args = _build_parser().parse_args(argv)
    try:
        settings = Settings.load(args.config)
        if args.backend:
            settings.backend = args.backend
        overrides = {}
        if args.provider:
            overrides["llm_provider"] = args.provider
            overrides["api_key"] = os.environ.get(KEY_ENV.get(args.provider, ""), "") or settings.api_key
        if args.model:
            overrides["llm_model"] = args.model
        if getattr(args, "max_steps", None):
            overrides["agent_max_steps"] = args.max_steps
        if overrides:
            settings = dataclasses.replace(settings, **overrides)
        setup_logging(settings.logs_dir)
        if args.command == "doctor":
            return _doctor(settings)
        if args.command == "screenshot":
            return _screenshot(settings, args.out, args.display)
        if args.command == "analyze":
            return _analyze(settings, args)
        if args.command == "find":
            return _find(settings, args)
        if args.command == "browse":
            return _browse(settings, args)
        if args.command == "llm-check":
            return _llm_check(settings)
        if args.command == "plan":
            return _plan(settings, args)
        if args.command == "agent":
            return asyncio.run(_agent(settings, args.goal))
        if args.command == "run":
            return asyncio.run(_run(settings, args.task_file))
        if args.command == "stop":
            settings.stop_file.parent.mkdir(parents=True, exist_ok=True)
            settings.stop_file.write_text("stop\n")
            print(f"Emergency stop requested ({settings.stop_file}).")
            return EXIT_OK
        if args.command == "reset-stop":
            settings.stop_file.unlink(missing_ok=True)
            print("Emergency stop cleared.")
            return EXIT_OK
    except OperatorError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return EXIT_BAD_INPUT
    except FileNotFoundError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return EXIT_BAD_INPUT
    return EXIT_BAD_INPUT


if __name__ == "__main__":
    raise SystemExit(main())
