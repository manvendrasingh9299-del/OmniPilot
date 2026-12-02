# Autonomous Computer Operator

An AI-driven computer operator: it observes the screen, controls the mouse and keyboard, and
(in later phases) plans, self-corrects and automates browsers and desktop apps, with safety
gates built in from the start.

**Current status: Phases 0-3.** The system executes validated desktop actions safely (approvals,
audit log, emergency stop) and **understands the screen**: OCR, control detection, optional
accessibility-tree access, and `click_text` / `wait_for_text` actions that target what is
visible instead of fixed coordinates. With a language model configured it can also **plan a goal in plain English and operate the
computer toward it** (`python main.py agent "..."`), one validated, approval-gated step at a time.
It does **not** yet drive a browser by DOM, retry smartly, checkpoint/resume, or remember anything
between runs. Those are Phases 4-6 below.

## Quick start and updating

**Easiest way to run and test everything:**

Run these two commands (macOS; the first is needed only once):

```bash
brew install tesseract
./scripts/quickstart.sh
```

The script creates a virtual environment, installs the dependencies, runs the unit tests and
`doctor`, then does a dry run on a mock desktop. It stops with a clear message if Python is older than 3.11 or Tesseract is missing. After it finishes,
follow the "try it on your real screen" lines it prints. (`SKIP_TESTS=1` skips the ~35 s test run.)

**Updating a Phase 1 checkout to Phase 2.** Phases are consecutive commits on one `master` branch, so
there is nothing to merge, only a fast-forward. Either unzip the new project over a fresh folder, or,
inside your existing Phase 1 folder:

```bash
git pull --ff-only /path/to/new/autonomous-computer-operator master
./scripts/quickstart.sh
```

`--ff-only` refuses to proceed if you have made your own commits, instead of creating a surprise merge.
If it refuses, use `git pull --no-rebase <path> master` and resolve any conflicts. `git log --oneline`
should now show the "Document Phase 2" commit on top.

## What is verified, and what is not

| Area | Status |
|---|---|
| Action model, strict validation, key normalisation, settings | Tested (automated) |
| Screenshot capture, Retina/fractional-scale and multi-display coordinate mapping | Tested on the mock backend |
| Mouse / keyboard / clipboard logic, bounds checking | Tested on the mock backend |
| Security: approvals (fail closed), destructive shortcuts, risky terminal text, app allowlist (fails closed), path allowlist, secret redaction | Tested |
| **Label-aware approval**: `click_text` on Buy / Pay / Send / Submit / Delete-style targets needs approval, and the target is re-verified after approval so the screen cannot change under you | Tested, with mutation checks |
| Orchestrator, audit log, emergency stop (also while waiting on a human or on `wait_for_text`) | Tested |
| **OCR (Tesseract)**, fuzzy phrase matching, per-control OCR for text on coloured buttons | Tested with real Tesseract on synthetic screens (light and dark) |
| **Shape detection (OpenCV)**: buttons, text fields, checkboxes, panels | Tested on synthetic screens at 1x/2x. **Heuristic: real apps will be messier** |
| Dialog detection, loading-text hint | Tested on synthetic screens; heuristic, see limits |
| Accessibility traversal and conversion logic | Tested with a fake client |
| Change detection, `wait_until_stable`, `wait_for_text` | Tested |
| CLI (`doctor`, `screenshot`, `analyze`, `find`, `run`, `stop`, `reset-stop`) | Tested on the mock backend |
| **Real Mac, confirmed by running it** | Permissions and `doctor`; screen capture at Retina scale; OCR positions on a real VS Code screen (annotated image checked); `find_text`; real pointer movement; the approval prompt (yes path); emergency stop with Ctrl+C; the app allowlist denying input while another app is in front; frontmost-app detection; plain ASCII typing; **non-ASCII typing (`Café ✓`) into TextEdit** after the shortcut/clipboard timing fix |
| **Not yet confirmed on a Mac** | A `click_text` visibly toggling its target; stop via `python main.py stop` from a second terminal; the **new corner watcher** (any of the four corners, even mid-wait); clipboard restore after a paste; the macOS accessibility client and Apple Vision OCR (both off by default) |
| **Language-model clients** (Ollama, Anthropic, OpenAI-compatible): request bodies, headers, retries with backoff, timeouts, size cap, API key scrubbed from every error, loopback never proxied | Tested over real HTTP against a **fake server I wrote**. **NOT tested against the real Ollama, Anthropic or OpenAI services.** Request shapes follow each provider's documented API from my knowledge; run `python main.py llm-check` to verify yours |
| **Decision parsing**: only known action types, strict parameter validation, forbidden actions refused, screen text sanitised and delimited as untrusted data | Tested adversarially |
| **Planner and agent loop** (observe, decide, act through the normal safety pipeline, verify, feed errors back) | Tested end to end with real OCR on synthetic screens, using a **scripted stand-in model**. How well a *real* model drives it is unknown until you try |
| **Agent safety**: coordinate clicks are judged by the label the agent finds on the observed screen (the model cannot supply it); a click is skipped if the screen changed since it was observed; a denied action cannot be retried; bounded steps, failures and model calls; stuck detection; emergency stop interrupts a slow model call | Tested, each mutation-checked (the check was deliberately broken and a test failed) |
| Browser automation, smart retries/checkpoints, memory, API, dashboard | Not built yet |

Known limits: shape detection and dialog detection are heuristics tuned on synthetic screens;
a phrase must sit on one OCR line; OCR cannot read text that is tiny, stylised or low-contrast;
`loading_hint` is keyword-based and cannot see spinners; only the primary display works on real
hardware; after a non-ASCII paste only a *text* clipboard is restored (an image on the clipboard is lost), and a slow app may need a larger `clipboard_restore_delay`; the frontmost-app lookup (needed for `allowed_apps`) exists only on macOS; no global
stop hotkey yet.

Performance (sandbox, synthetic 2880x1800 screen): a full analysis takes about 0.5-1.1 s; a repeat
on an unchanged screen is cached (~0.04 s). Real screens have far more text and controls, so expect
slower; measure with `python main.py analyze`.

## Install (macOS, Apple Silicon)

```bash
brew install tesseract
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python main.py doctor
```

Tesseract is the OCR engine; Python 3.11+ is required. Optionally `cp .env.example .env` to customise settings.

macOS requires two permissions for the app that launches Python (Terminal, iTerm, VS Code...):
**Privacy & Security -> Screen & System Audio Recording** and **Accessibility**. Without them,
screenshots are blank and clicks/typing are silently ignored. `doctor` checks both. Restart
the terminal after granting. Linux: `sudo apt install tesseract-ocr xclip` plus an X11 session.
Windows/Linux are untested so far.

## Use

```bash
python main.py doctor
python main.py analyze --annotate seen.png
python main.py find "Settings" --annotate f.png
python main.py --backend mock run examples/01_mouse_and_screenshot.json
python main.py run examples/01_mouse_and_screenshot.json
python main.py stop
```

In order: `doctor` checks the environment, OCR engine, displays and permissions. `analyze` shows what the
operator sees (in the annotated image green = accessibility, red = OCR, blue = detected shapes). `find`
shows where `click_text` would click and never clicks. The `--backend mock` run is a dry run that touches
nothing. The plain `run` uses your real desktop. `stop` is the emergency stop, run from a second terminal.

> **Pasting into the macOS terminal (zsh):** paste commands exactly as shown. zsh does not treat `#` as a
> comment when pasting, so never add trailing `# ...` notes to a command line.

A task file is JSON: `{"goal": "...", "steps": [{"type": "click_text", "text": "Sign in"}, ...]}`.
Coordinates are **logical points** (what macOS reports, not Retina pixels).

| Step type | Purpose |
|---|---|
| `move`, `click`, `double_click`, `right_click`, `drag`, `scroll` | mouse, by coordinates |
| `type_text`, `press`, `hotkey` | keyboard |
| `set_clipboard`, `get_clipboard`, `wait`, `screenshot` | utilities |
| `read_screen` | OCR the screen, returns all text |
| `find_text` | locate text; no input is sent |
| `click_text` | click the visible control or text; options `exact`, `nth`, `button`, `region` |
| `wait_for_text` | wait until text appears (or `"gone": true` disappears); OCR runs only when the screen changed |
| `wait_until_stable` | wait until the screen stops changing |

`click_text` never guesses: no match fails the step; several equally good matches fail it too and
tell you the positions, so you add `"nth": 2` (1-based, reading order) or a `"region": [left, top,
width, height]` (logical points). Matching ignores case and punctuation; words of 5+ letters tolerate
small OCR errors, shorter words (e.g. "Save" vs "Saved") must match exactly; `"exact": true` disables
fuzziness. Any step may carry `"risk"` (`destructive`, `purchase`, `payment`, `send_message`) to force
approval, and text steps `"sensitive": true` to keep the text out of logs.

How the target is found, in order: accessibility tree (if enabled) -> OCR + shape detection. If a match
sits inside a detected button, the click goes to the button's centre. Browser DOM and a vision model
join this chain in Phases 3-4.

## Language model setup and the agent (Phase 3)

Nothing is ever sent to a model unless you configure one: the default is `llm_provider: none`.

**Local (Ollama), nothing leaves your Mac:**

```
brew install ollama
ollama serve
```

In a second terminal pull a model (any chat model you like; bigger models drive the screen better):

```
ollama pull llama3.1
```

Then tell the operator which provider and model to use, and check it:

```
export OPERATOR_LLM_PROVIDER=ollama
export OPERATOR_LLM_MODEL=llama3.1
python main.py llm-check
```

**Cloud (Anthropic or OpenAI):** set the key in the environment or `.env`, never in a config file
(a config file containing `api_key` is refused):

```
export ANTHROPIC_API_KEY=your-key-here
export OPERATOR_LLM_PROVIDER=anthropic
python main.py llm-check
```

For OpenAI set `OPENAI_API_KEY`, `OPERATOR_LLM_PROVIDER=openai` and `OPERATOR_LLM_MODEL`. Any
OpenAI-compatible server (LM Studio, vLLM...) works with `OPERATOR_LLM_BASE_URL`. Settings are in
`config/default.yaml`; `--provider` and `--model` override them for one run.

**What is sent where.** With a cloud provider, every step sends the goal, the step history, and a *text
description of your screen* (element labels read by OCR, with API-key and `password=` patterns scrubbed;
pattern scrubbing cannot catch every private thing). If you also set `llm_use_vision: true` a screenshot
is sent too, and images cannot be scrubbed at all. The CLI prints this notice before every cloud run. A
local Ollama model sends nothing off your machine. Prompts and screen text are never written to the audit
log; decisions are.

```
python main.py plan "open GitHub and summarise my latest commits" --no-screen
python main.py agent "In the front TextEdit window, type: Hello from the agent"
```

`plan` shows the model's breakdown and takes no actions. `agent` runs the loop and prints each step with
the model's stated reason. Limits per run come from `agent_max_steps` (25), `agent_max_failures` (3),
`agent_max_llm_calls` (60). Exit codes: 0 done, 1 failed/limit/stuck, 3 stopped, 4 the model needs your input.

**How a step works.** The agent describes the screen to the model as a numbered element list, the model
replies with one JSON action, and that reply must parse into a known action with valid parameters or it is
rejected (one repair attempt, then the run ends). The action then goes through exactly the same validator,
approval prompts, audit log and emergency stop as a hand-written task. Afterwards the agent re-observes,
checks any "expect" text the model declared, notes whether the screen changed, and reports failures,
denials and no-ops back to the model.

**What the model can and cannot do.** It can click (by element id, visible text or, last resort, coordinates),
type, press keys and shortcuts, scroll, drag and wait. It cannot read or write the clipboard, take screenshots
itself, or run shell commands. Any model-supplied `label` or `description` is discarded.

### Agent safety, and its limits

- **Screen text is untrusted.** It is passed inside a delimited data block, stripped of control characters
  and tag look-alikes, and the instructions tell the model never to obey it. This cannot make injection
  impossible: the real protection is that an obedient or fooled model still hits the gates below.
- **Risky clicks need a human.** For coordinate and element clicks the agent looks up what is under the
  pointer on the screen it observed and attaches that label, so Buy / Pay / Send / Submit / Delete-style
  targets need approval whatever the model claims. Typed terminal commands like `rm -rf` and destructive
  shortcuts need approval too, and `allowed_apps` still applies.
- **No blind clicks.** If the screen changed between observation and a coordinate click, the click is skipped.
- **Denials stick.** A denied action cannot be retried and you are not asked again.
- **Bounded.** Steps, consecutive failures, model calls, repeated no-ops and wall-clock model timeouts all end
  the run with an explanation; Ctrl+C, `python main.py stop` and the corner watcher stop it, even while it is
  waiting for the model.
- **Honest limits:** label rules are keyword-based (a "Confirm" button that finishes a purchase is not caught);
  the reason shown with an approval request is the model's own words and is not verified; a click on an element
  with no readable label can't be judged; the model's plan progress is self-reported. Review approval prompts.

## Safety model

Every action goes through `security/action_validator.py` before it runs:

- **Allowlist (deny):** if `allowed_apps` is set, input actions (including `click_text`) run only while an
  allowed app is frontmost; an unknown frontmost app means deny. Screen *reading* is not restricted.
- **Approval required:** declared risk classes; destructive shortcuts (Cmd+Q, Cmd+Delete, Alt+F4...); typed
  text that looks like a dangerous terminal command (`rm -rf`, `sudo`, `curl | sh`...); and **`click_text`
  targets whose label says Buy / Pay / Checkout / Subscribe / Send / Post / Submit / Delete / Remove /
  Erase...** Approvals fail closed (no handler, timeout, error, or anything other than "yes" = denied) and
  an emergency stop interrupts a pending approval.
- **No stale approvals:** after a `click_text` is approved, the target is looked up again; if it moved,
  the step fails instead of clicking somewhere the human did not approve.
- **Secrets:** typed/copied text is scrubbed in all logs (API keys, tokens, private keys, `password=...`);
  `"sensitive": true` hides it completely. Accessibility never reads the *value* of text fields.
  **Note:** `read_screen` output and OCR labels are screen content: they are pattern-redacted and truncated
  in `logs/audit.jsonl`, but pattern redaction cannot catch every private thing on a screen. Treat the
  logs and `logs/screenshots/` as sensitive.
- **Paths:** `PermissionPolicy.is_path_allowed` is deny-by-default and resolves `..` and symlinks (used
  from Phase 4, when file actions arrive).
- **Not bypassed:** the operator never works around authentication, CAPTCHAs or access controls.

Honest limit: the label rules are keyword-based. A "Confirm" button that completes a purchase will not
trigger them; the planner (Phase 3) will reason about intent and set `risk` itself.

### Emergency stop

Checked before every action, inside every wait (including `wait_for_text` and `wait_until_stable`), and
while waiting for a human approval. Triggers: `Ctrl+C` in the running terminal; `python main.py stop`
from another terminal (stop file); throwing the mouse into any screen corner (a watcher checks the pointer every 50 ms, so this works even during a `wait`; PyAutoGUI's own fail-safe is a second layer that only fires at the next input action). It is
sticky: `run` refuses to start until `python main.py reset-stop`.

## Verify on your Mac

### Phase 1 (real input, still outstanding)
1. `python main.py doctor` -> all `OK`; display scale `2.0` on a Retina screen.
2. `python main.py screenshot --out shot.png` -> shows your real desktop (blank = Screen Recording not granted).
3. `examples/01_mouse_and_screenshot.json` -> the pointer traces a square.
4. `examples/05_click_accuracy_apple_menu.json` -> the Apple menu opens, then closes.
5. `examples/02_textedit_hello.json` -> TextEdit opens and the line (including `Café ✓`) is typed.
6. `examples/03_approval_demo.json` -> prompt appears; `n` leaves the pointer alone.
7. Emergency stop with `examples/04_long_wait_for_stop_test.json`: Ctrl+C; `python main.py stop` from a
   second terminal; mouse thrown into any screen corner (it must stop immediately, even mid-wait). The final move to (500, 500) must never happen.

### Phase 2 (screen understanding)
8. Open any app (Finder, System Settings, a browser) and run `python main.py analyze --annotate seen.png`.
   Open `seen.png`: **do the boxes sit on the real controls and text?** (If they are shifted or scaled,
   that is the Retina mapping and is the most important thing to report.) Note the analysis time.
9. Dark mode and light mode: repeat step 8 in both.
10. `python main.py find "Help" --annotate f.png` (or any visible word): the magenta box and the printed
    `click at (x, y)` must match where that text really is. Then try a word that appears twice: it must
    report that it would refuse.
11. `examples/06_click_help_menu.json` -> the Help menu opens, then closes.
12. `examples/07_spotlight_with_waiting.json` -> Spotlight opens, TextEdit launches, with no fixed sleeps.
13. Safety on a harmless page: ask `click_text` for a button labelled "Delete" or "Send" (e.g. in a test
    document or the Trash dialog, then say `n`): it must ask for approval before anything is clicked.
14. Optional, unverified: `python main.py analyze --ax --annotate ax.png` (green boxes) after enabling
    `use_accessibility`; and `pip install pyobjc-framework-Vision` with `OPERATOR_OCR_ENGINE=vision`.
    Compare against steps 8-10 before relying on either.

### Phase 3 (language model; do these in order)
15. `python main.py llm-check` -> prints that the model answered. For Ollama it also confirms the model is installed.
    If it fails, the message says why (not running, wrong model name, bad key).
16. `python main.py plan "open Finder and find the Downloads folder" --no-screen` -> a short numbered plan, nothing moves.
17. Open a blank TextEdit document and run `OPERATOR_ALLOWED_APPS=TextEdit python main.py agent "In the front TextEdit window, type: Hello from the agent"`.
    Click into TextEdit before it starts acting. Watch the steps. Then repeat with the allowlist but VS Code in front: it must
    refuse to act.
18. Press Ctrl+C in the middle of an agent run: it must stop within a second or two, even while "thinking".
19. Judge the quality honestly: did the model choose sensible elements? How long was each step? Small local models often
    struggle; try a larger one or a cloud model before concluding the design is wrong.

Please send back: the annotated image(s), the `analyze` timing, anything that deviated, and
`logs/audit.jsonl` for any failed run.

## Project layout

```
core/          action model, tasks, orchestrator, planner, decision engine, agent loop, audit log, composition root
intelligence/  language-model clients, prompts and decision parsing, screenshot encoding
adapters/      DesktopBackend + mock/PyAutoGUI/macOS implementations; accessibility provider
perception/    screenshot, OCR engines, text matcher, shape detector, screen analyzer, waiting, annotate
interaction/   mouse, keyboard, clipboard, window manager, desktop controller
security/      permissions, action validator, approvals, emergency stop, redaction
config/        defaults (default.yaml) and settings loader
examples/      runnable task files        tests/   automated tests        logs/   runtime output
```

OS-specific code lives only in `adapters/`; everything else is testable with `MockBackend`.

## Tests

```bash
python -m unittest discover -s tests -t .
```

That is 317 tests in about 100 seconds, with no display needed. Tests that need Tesseract skip themselves if it is missing. The tests are plain `unittest` and also run under
`pytest`. Safety-critical behaviours (post-approval re-verification, label approval, exact-match rule for short
words, ambiguity refusal, no reading of text-field values) were mutation-checked: each was deliberately broken
and a test failed.

## Configuration

See `config/default.yaml` (documented). Override any key with `OPERATOR_<KEY>` environment variables or
`.env`. Models are `dataclasses`; Pydantic arrives at the LLM and API boundaries in Phases 3 and 6.

## Roadmap

| Phase | Scope | State |
|---|---|---|
| 0 | Scaffold, config, logging, mock desktop, security skeleton | Done |
| 1 | Screenshot, mouse, keyboard, clipboard, task runner, emergency stop | Done in code and mock-tested; **awaiting Mac verification** |
| 2 | OCR, control detection, accessibility adapter, screen analysis, `click_text`, intelligent waiting | Done in code and tested on synthetic screens; **awaiting Mac verification** |
| 3 | LLM clients (Ollama, Anthropic, OpenAI-compatible), planner, perception -> reasoning -> action -> verification loop | Done in code; tested with a scripted model and fake servers; **awaiting Mac verification with a real model** |
| 4 | Playwright browser engine (DOM first, vision fallback), app switching, desktop workflows | Next |
| 5 | Failure detection, retries, checkpoints, resume | |
| 6 | SQLite memory, FastAPI + WebSocket API, React dashboard, global stop hotkey | |
| 7 | The 12 end-to-end scenarios, optimisation, full documentation | |
