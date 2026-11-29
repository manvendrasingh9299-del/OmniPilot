import subprocess
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pyautogui
import pyperclip
import Quartz

from adapters import create_backend

SAMPLE = "é✓"
backend = create_backend("auto", failsafe=True, key_delay=0.1, paste_restore_delay=0.6)


def in_thread(fn):
    errors = []

    def run():
        try:
            fn()
        except BaseException as exc:
            errors.append(exc)

    worker = threading.Thread(target=run)
    worker.start()
    worker.join()
    if errors:
        raise errors[0]


def with_pause(seconds, fn):
    backend._pg.PAUSE = seconds
    try:
        fn()
    finally:
        backend._pg.PAUSE = 0.0


def osascript_paste():
    pyperclip.copy(SAMPLE)
    time.sleep(0.2)
    script = 'tell application "System Events" to keystroke "v" using command down'
    subprocess.run(["osascript", "-e", script], check=True, timeout=10)


def quartz_paste():
    pyperclip.copy(SAMPLE)
    time.sleep(0.2)
    flags = Quartz.kCGEventFlagMaskCommand
    for down in (True, False):
        event = Quartz.CGEventCreateKeyboardEvent(None, 9, down)
        Quartz.CGEventSetFlags(event, flags)
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, event)
        time.sleep(0.05)


VARIANTS = [
    ("B1 project backend, main thread", lambda: backend.type_text(SAMPLE)),
    ("B2 project backend, worker thread", lambda: in_thread(lambda: backend.type_text(SAMPLE))),
    ("B3 backend + PAUSE 0.1, main thread",
     lambda: with_pause(0.1, lambda: backend.type_text(SAMPLE))),
    ("B4 backend + PAUSE 0.1, worker thread",
     lambda: in_thread(lambda: with_pause(0.1, lambda: backend.type_text(SAMPLE)))),
    ("B5 osascript paste, worker thread", lambda: in_thread(osascript_paste)),
    ("B6 Quartz Cmd+V paste, worker thread", lambda: in_thread(quartz_paste)),
]


def main():
    saved = pyperclip.paste()
    print("Click into a blank TextEdit document now...", flush=True)
    for n in range(8, 0, -1):
        print(f"  starting in {n}", flush=True)
        time.sleep(1)
    for name, run in VARIANTS:
        print(f"-> {name}", flush=True)
        try:
            backend.type_text(name.split()[0] + " ")
            run()
        except Exception as exc:
            print(f"   ERROR: {type(exc).__name__}: {exc}", flush=True)
        time.sleep(0.8)
        pyautogui.press("enter")
        time.sleep(0.3)
    pyperclip.copy(saved)
    print("Done. Look at TextEdit: which lines show é✓, which show only 'v' or nothing?", flush=True)


if __name__ == "__main__":
    main()
