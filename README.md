# Autonomous Computer Operator

An AI-driven computer operator: it observes the screen, controls the mouse and keyboard, and
(in later phases) plans, self-corrects and automates browsers and desktop apps, with safety
gates built in from the start.

**Current status: Phase 0 + Phase 1 (foundation).** The system can execute a validated list
of desktop actions safely, with approvals, an audit log and an emergency stop. It does **not**
yet understand the screen (OCR), call an LLM, drive a browser, retry or plan. Those are
Phases 2-6 below.

## What is verified, and what is not

| Area | Status |
|---|---|
| Action model and strict validation, key normalisation | Tested (automated, mock backend) |
| Settings (YAML < `.env` < environment) | Tested |
| Screenshot capture, Retina/fractional-scale and multi-display coordinate mapping | Tested against the mock backend |
| Mouse / keyboard / clipboard logic, bounds checking | Tested against the mock backend |
| Security policy: approvals, destructive shortcuts, risky terminal text, app allowlist (fails closed), path allowlist (resists `..` and symlinks), secret redaction | Tested |
| Orchestrator: success, failure + evidence screenshot, approvals, audit log | Tested |
| Emergency stop (programmatic, stop file; during waits, between actions and while awaiting a human) | Tested |
| CLI (`doctor`, `screenshot`, `run`, `stop`, `reset-stop`) | Tested on the mock backend |
| **PyAutoGUI backend, macOS backend (frontmost app, permission checks), real screenshots, real clicks/typing, non-ASCII typing via paste, mouse-corner fail-safe** | **Written, NOT yet verified on a real desktop.** Use the checklist below. |
| OCR, UI detection, LLM planning, browser automation, retries, memory, API, dashboard | Not built yet |

Known limits in this phase: only the primary display is supported on real hardware; the
frontmost-app lookup (needed for `allowed_apps`) exists only on macOS; there is no global
hotkey for the emergency stop yet (see "Emergency stop" for what exists).

## Install (macOS, Apple Silicon)

```bash
python3 -m venv .venv && source .venv/bin/activate     # Python 3.11+
pip install -r requirements.txt
cp .env.example .env                                    # optional
python main.py doctor
```

macOS requires two permissions for the app that launches Python (Terminal, iTerm, VS Code...):
**Privacy & Security -> Screen & System Audio Recording** and **Accessibility**. Without them,
screenshots are blank and clicks/typing are silently ignored. `doctor` checks both. Restart
the terminal after granting.

Windows/Linux: `pip install -r requirements.txt` (Linux also needs `xclip` or `xsel` for the
clipboard and an X11 session). These platforms are untested so far.

## Use

```bash
python main.py doctor                         # environment, displays, permissions
python main.py screenshot --out shot.png      # capture the screen
python main.py --backend mock run examples/01_mouse_and_screenshot.json   # dry run, touches nothing
python main.py run examples/01_mouse_and_screenshot.json                  # real desktop
python main.py stop                           # emergency stop, from a second terminal
python main.py reset-stop
```

A task file is JSON: `{"goal": "...", "steps": [{"type": "click", "x": 100, "y": 200}, ...]}`.
Coordinates are **logical points** (what macOS reports, not Retina pixels). Supported step types:
`move`, `click`, `double_click`, `right_click`, `drag`, `scroll`, `type_text`, `press`, `hotkey`,
`wait`, `screenshot`, `get_clipboard`, `set_clipboard`. Unknown types, missing/extra parameters and
wrong value types are rejected before anything runs. Any step may carry `"risk"` set to
`destructive`, `purchase`, `payment` or `send_message` to force a human approval, and
`"sensitive": true` on text steps so the text never appears in logs.

## Safety model

Every action goes through `security/action_validator.py` before it runs:

- **Allowlist (deny):** if `allowed_apps` is set, input actions run only while an allowed app is
  frontmost. If the frontmost app cannot be determined, the action is denied.
- **Approval required:** declared risk classes, destructive shortcuts (Cmd+Q, Cmd+Delete,
  Alt+F4, force quit...) and typed text that looks like a dangerous terminal command
  (`rm -rf`, `sudo`, `curl | sh`, ...). Approvals fail closed: no handler, timeout, error or anything
  other than an explicit "yes" means *denied*.
- **Secrets:** typed/copied text is scrubbed (API keys, tokens, private keys, `password=...`) in
  all logs, and `"sensitive": true` hides it completely. The audit log (`logs/audit.jsonl`) records
  every decision, action, duration and error. No credentials are stored.
- **Paths:** `PermissionPolicy.is_path_allowed` is deny-by-default and resolves `..` and symlinks.
  No file-touching action exists yet; it is in place for Phase 4.
- **Not bypassed:** the operator never works around authentication, CAPTCHAs or access controls.

Honest limits: the validator judges actions, not intent. Detecting that a click means "Buy now" needs
the planner (Phase 3), which will set `risk` automatically. Until then, mark such steps yourself.

### Emergency stop

Checked before every action, inside every wait, and while waiting for a human approval. Triggers:
`Ctrl+C` in the running terminal; `python main.py stop` from another terminal (stop file);
throwing the mouse into a screen corner (PyAutoGUI fail-safe, on by default). The stop is sticky:
`run` refuses to start until `python main.py reset-stop`. A global keyboard hotkey and an API
endpoint come in Phase 6.

## Verify on your Mac (Phase 1 exit checklist)

Run in order and report anything that deviates:

1. `python main.py doctor` -> every line `OK`; display scale should read `2.0` on a Retina screen.
2. `python main.py screenshot --out shot.png` -> open it: it must show your real desktop, not blank
   or wallpaper-only (blank means Screen Recording is not granted).
3. `python main.py run examples/01_mouse_and_screenshot.json` -> the pointer traces a square.
4. `python main.py run examples/05_click_accuracy_apple_menu.json` -> the Apple menu opens, then closes.
5. `python main.py run examples/02_textedit_hello.json` -> TextEdit opens and the line (including
   `Café ✓`) is typed. This exercises the paste path for non-ASCII text.
6. `python main.py run examples/03_approval_demo.json` -> prompt appears; `n` leaves the pointer alone.
7. Emergency stop: start `examples/04_long_wait_for_stop_test.json`, then stop it with each of:
   `Ctrl+C`; `python main.py stop` in a second terminal (then `reset-stop`); the mouse-corner
   fail-safe. In each case the final move to (500, 500) must never happen.
8. Check `logs/audit.jsonl` and `logs/screenshots/`.

## Project layout

```
core/          action model, tasks, orchestrator, audit log, state, composition root
adapters/      DesktopBackend interface + mock, PyAutoGUI and macOS implementations
perception/    screenshot capture and coordinate mapping
interaction/   mouse, keyboard, clipboard, window manager, desktop controller
security/      permissions, action validator, approvals, emergency stop, redaction
config/        defaults (default.yaml) and settings loader
examples/      runnable task files        tests/   automated tests        logs/   runtime output
```

OS-specific code lives only in `adapters/`. Everything else talks to `DesktopBackend`, which is
why the whole system is testable with `MockBackend` and portable by adding an adapter.

## Tests

```bash
python -m unittest discover -s tests -t .      # 79 tests, no display needed
```

The tests are plain `unittest` and are also collected by `pytest` (`pip install -r requirements-dev.txt`).

## Configuration

See `config/default.yaml` (documented). Override any key with an `OPERATOR_<KEY>` environment
variable or `.env`. Note: models here are `dataclasses`; Pydantic will be introduced at the
LLM and API boundaries in Phases 3 and 6.

## Roadmap

| Phase | Scope | State |
|---|---|---|
| 0 | Scaffold, config, logging, mock desktop, security skeleton | Done (mock-tested) |
| 1 | Screenshot, mouse, keyboard, clipboard, task runner, emergency stop | Done in code and mock-tested; **awaiting Mac verification** |
| 2 | OCR, UI element detection, accessibility (AX) adapter, screen analysis | Next |
| 3 | Ollama + cloud LLM client, planner, perception -> reasoning -> action -> verification loop | |
| 4 | Playwright browser engine, app switching, desktop workflows | |
| 5 | Failure detection, retries, checkpoints, resume | |
| 6 | SQLite memory, FastAPI + WebSocket API, React dashboard, global stop hotkey | |
| 7 | The 12 end-to-end scenarios, optimisation, full documentation | |
