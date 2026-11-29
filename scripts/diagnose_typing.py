"""Find which keyboard methods work on this Mac.

Open TextEdit with a blank document, run this script, and click into the document during
the countdown. Each method types one labelled line; report which lines appear correctly.
"""

import subprocess
import time

import pyautogui
import pyperclip
import Quartz

KEY_V = 9  # hardware keycode of the V key on a US keyboard layout
SAMPLE = " ok é✓"


def quartz_key(keycode, flags, down):
    event = Quartz.CGEventCreateKeyboardEvent(None, keycode, down)
    if flags:
        Quartz.CGEventSetFlags(event, flags)
    Quartz.CGEventPost(Quartz.kCGHIDEventTap, event)


def quartz_cmd_v():
    flags = Quartz.kCGEventFlagMaskCommand
    quartz_key(KEY_V, flags, True)
    time.sleep(0.05)
    quartz_key(KEY_V, flags, False)


def quartz_type(text):
    for i in range(0, len(text), 8):
        chunk = text[i:i + 8]
        for down in (True, False):
            event = Quartz.CGEventCreateKeyboardEvent(None, 0, down)
            Quartz.CGEventKeyboardSetUnicodeString(event, len(chunk), chunk)
            Quartz.CGEventPost(Quartz.kCGHIDEventTap, event)
        time.sleep(0.02)


def keydown_paste():
    pyautogui.keyDown("command")
    time.sleep(0.1)
    pyautogui.press("v")
    time.sleep(0.1)
    pyautogui.keyUp("command")


def osascript_paste():
    script = 'tell application "System Events" to keystroke "v" using command down'
    subprocess.run(["osascript", "-e", script], check=True, timeout=10)


def paste_with(label, paste):
    def go():
        pyperclip.copy(label + SAMPLE)
        time.sleep(0.2)
        paste()
    return go


METHODS = [
    ("A1 pyautogui.write (plain ASCII)", lambda: pyautogui.write("A1 write ok", interval=0.02)),
    ("A2 paste via pyautogui.hotkey (current method)",
     paste_with("A2 hotkey paste", lambda: pyautogui.hotkey("command", "v"))),
    ("A3 paste via keyDown/keyUp with delays", paste_with("A3 keydown paste", keydown_paste)),
    ("A4 paste via osascript", paste_with("A4 osascript paste", osascript_paste)),
    ("A5 paste via Quartz Cmd+V", paste_with("A5 quartz paste", quartz_cmd_v)),
    ("A6 direct unicode typing via Quartz (no clipboard)",
     lambda: quartz_type("A6 unicode typing" + SAMPLE)),
]


def main():
    saved = pyperclip.paste()
    print("Click into a blank TextEdit document now...", flush=True)
    for n in range(8, 0, -1):
        print(f"  starting in {n}", flush=True)
        time.sleep(1)
    for name, method in METHODS:
        print(f"-> {name}", flush=True)
        try:
            method()
        except Exception as exc:  # report and keep going
            print(f"   ERROR: {type(exc).__name__}: {exc}", flush=True)
        time.sleep(0.6)
        pyautogui.press("enter")
        time.sleep(0.2)
    pyperclip.copy(saved)
    print("Done. Look at TextEdit: which lines appeared, and are é and ✓ correct?", flush=True)


if __name__ == "__main__":
    main()
