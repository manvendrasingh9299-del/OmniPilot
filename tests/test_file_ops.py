import os
import tempfile
import unittest
from pathlib import Path

from adapters.mock import MockBackend
from core.actions import Action, ActionType
from core.errors import ActionError, PermissionDeniedError
from core.task_manager import Task, TaskStatus
from interaction.file_ops import MAX_LISTING, FileOps
from security.permissions import PermissionPolicy
from tests.helpers import SystemTestCase


class FileOpsCase(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(lambda: __import__("shutil").rmtree(self.root, ignore_errors=True))
        self.work = self.root / "work"
        self.work.mkdir()
        self.outside = self.root / "outside"
        self.outside.mkdir()
        (self.outside / "secret.txt").write_text("secret")
        self.backend = MockBackend()
        self.ops = FileOps(PermissionPolicy.build(allowed_directories=[self.work]), self.backend)


class PermissionTests(FileOpsCase):
    def test_nothing_is_allowed_until_directories_are_configured(self):
        ops = FileOps(PermissionPolicy.build(), self.backend)
        for call in (lambda: ops.list_dir(str(self.work)), lambda: ops.make_folder(str(self.work / "x")),
                     lambda: ops.move_path(str(self.work / "a"), str(self.work / "b")), lambda: ops.open_path(str(self.work))):
            with self.assertRaisesRegex(PermissionDeniedError, "No allowed directories"):
                call()

    def test_paths_outside_the_allowed_directories_are_refused(self):
        for path in (str(self.outside), str(self.outside / "secret.txt"), "/etc/passwd", str(self.work / ".." / "outside"),
                     str(self.work) + "-sibling", "~", "/"):
            with self.subTest(path=path), self.assertRaisesRegex(PermissionDeniedError, "outside the allowed directories"):
                self.ops.list_dir(path)

    def test_symlink_escapes_are_refused(self):
        os.symlink(self.outside, self.work / "link")
        with self.assertRaises(PermissionDeniedError):
            self.ops.list_dir(str(self.work / "link"))
        with self.assertRaises(PermissionDeniedError):
            self.ops.open_path(str(self.work / "link" / "secret.txt"))
        os.symlink(self.outside / "secret.txt", self.work / "filelink")
        with self.assertRaises(PermissionDeniedError):
            self.ops.open_path(str(self.work / "filelink"))

    def test_the_allowed_directory_itself_and_children_work(self):
        self.assertEqual(self.ops.list_dir(str(self.work))["count"], 0)
        self.ops.make_folder(str(self.work / "a" / "b"))


class ListTests(FileOpsCase):
    def test_listing(self):
        (self.work / "b.txt").write_text("12345")
        (self.work / "A.txt").write_text("")
        (self.work / "sub").mkdir()
        os.symlink(self.work / "b.txt", self.work / "ln")
        r = self.ops.list_dir(str(self.work))
        self.assertEqual([(e["name"], e["type"]) for e in r["entries"]], [("A.txt", "file"), ("b.txt", "file"), ("ln", "link"), ("sub", "folder")])
        self.assertEqual(next(e for e in r["entries"] if e["name"] == "b.txt")["size"], 5)
        self.assertIn("file   b.txt (5 bytes)", r["text"])
        self.assertEqual(self.ops.list_dir(str(self.work / "sub"))["text"], "(empty folder)")

    def test_listing_is_capped(self):
        for i in range(MAX_LISTING + 5):
            (self.work / f"f{i:04}").write_text("")
        r = self.ops.list_dir(str(self.work))
        self.assertEqual((r["count"], r["truncated"]), (MAX_LISTING, True))
        self.assertIn("more entries not shown", r["text"])

    def test_not_a_folder(self):
        (self.work / "f.txt").write_text("x")
        with self.assertRaisesRegex(ActionError, "is not a folder"):
            self.ops.list_dir(str(self.work / "f.txt"))


class MakeFolderTests(FileOpsCase):
    def test_creates_nested_folders_and_is_idempotent(self):
        r = self.ops.make_folder(str(self.work / "x" / "y"))
        self.assertEqual((r["created"], (self.work / "x" / "y").is_dir()), (True, True))
        self.assertFalse(self.ops.make_folder(str(self.work / "x" / "y"))["created"])

    def test_refuses_to_replace_a_file(self):
        (self.work / "f").write_text("x")
        with self.assertRaisesRegex(ActionError, "exists and is not a folder"):
            self.ops.make_folder(str(self.work / "f"))


class MoveTests(FileOpsCase):
    def test_move_and_rename(self):
        (self.work / "a.txt").write_text("hello")
        (self.work / "dest").mkdir()
        self.ops.move_path(str(self.work / "a.txt"), str(self.work / "dest" / "b.txt"))
        self.assertEqual(((self.work / "dest" / "b.txt").read_text(), (self.work / "a.txt").exists()), ("hello", False))

    def test_never_overwrites(self):
        (self.work / "a.txt").write_text("A")
        (self.work / "b.txt").write_text("B")
        with self.assertRaisesRegex(ActionError, "already exists; refusing to overwrite"):
            self.ops.move_path(str(self.work / "a.txt"), str(self.work / "b.txt"))
        self.assertEqual(((self.work / "a.txt").read_text(), (self.work / "b.txt").read_text()), ("A", "B"))
        (self.work / "folder").mkdir()
        with self.assertRaisesRegex(ActionError, "already exists"):
            self.ops.move_path(str(self.work / "a.txt"), str(self.work / "folder"))      # no silent "move into"

    def test_both_ends_must_be_allowed(self):
        (self.work / "a.txt").write_text("A")
        with self.assertRaises(PermissionDeniedError):
            self.ops.move_path(str(self.work / "a.txt"), str(self.outside / "stolen.txt"))
        with self.assertRaises(PermissionDeniedError):
            self.ops.move_path(str(self.outside / "secret.txt"), str(self.work / "taken.txt"))
        self.assertTrue((self.outside / "secret.txt").exists())
        self.assertTrue((self.work / "a.txt").exists())

    def test_other_errors(self):
        with self.assertRaisesRegex(ActionError, "does not exist"):
            self.ops.move_path(str(self.work / "nope"), str(self.work / "x"))
        (self.work / "d").mkdir()
        with self.assertRaisesRegex(ActionError, "into itself"):
            self.ops.move_path(str(self.work / "d"), str(self.work / "d" / "inner"))
        (self.work / "f").write_text("x")
        with self.assertRaisesRegex(ActionError, "does not exist; create it first"):
            self.ops.move_path(str(self.work / "f"), str(self.work / "missing" / "f"))

    def test_there_is_no_delete_operation_anywhere(self):
        self.assertFalse([m for m in dir(FileOps) if "delete" in m.lower() or "remove" in m.lower() or "unlink" in m.lower()])
        self.assertFalse([t for t in ActionType if any(w in t.value for w in ("delete", "remove", "trash", "unlink", "rm"))])


class OpenTests(FileOpsCase):
    def test_open_a_file_and_a_folder(self):
        (self.work / "doc.txt").write_text("x")
        self.ops.open_path(str(self.work / "doc.txt"))
        self.ops.open_path(str(self.work))
        self.assertEqual([e[1] for e in self.backend.events_of("open_path")], [str(self.work / "doc.txt"), str(self.work)])

    def test_executables_installers_and_scripts_are_never_opened(self):
        for name in ("tool.app", "run.command", "x.sh", "setup.pkg", "disk.dmg", "a.exe", "b.bat", "c.scpt", "d.workflow",
                     "e.jar", "f.ps1", "UPPER.SH", "g.terminal"):
            path = self.work / name
            path.write_text("x") if not name.endswith(".app") else path.mkdir()
            with self.subTest(name=name), self.assertRaisesRegex(PermissionDeniedError, "cannot be opened"):
                self.ops.open_path(str(path))
        self.assertEqual(self.backend.events_of("open_path"), [])

    def test_missing_path(self):
        with self.assertRaisesRegex(ActionError, "does not exist"):
            self.ops.open_path(str(self.work / "nope.txt"))


class ThroughTheOrchestratorTests(SystemTestCase):
    def build(self, allowed=True):
        self.root = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(lambda: __import__("shutil").rmtree(self.root, ignore_errors=True))
        (self.root / "work").mkdir()
        return self.make_system(allowed_directories=[str(self.root / "work")] if allowed else [])

    async def test_actions_work_inside_the_allowed_directory(self):
        s = self.build()
        w = self.root / "work"
        t = await s.orchestrator.run_task(Task.from_dict({"goal": "organise", "steps": [
            {"type": "make_folder", "path": str(w / "projects")},
            {"type": "list_dir", "path": str(w)},
            {"type": "open_path", "path": str(w / "projects")}]}))
        self.assertIs(t.status, TaskStatus.COMPLETED, t.error)
        self.assertIn("folder projects", t.steps[1].data["text"])
        self.assertTrue((w / "projects").is_dir())

    async def test_denied_before_anything_touches_the_disk(self):
        s = self.build()
        for step in ({"type": "make_folder", "path": str(self.root / "outside-folder")},
                     {"type": "list_dir", "path": "/etc"}, {"type": "open_path", "path": "/etc/passwd"},
                     {"type": "move_path", "src": str(self.root / "work" / "a"), "dst": "/tmp/stolen"}):
            t = await s.orchestrator.run_task(Task.from_dict({"goal": "x", "steps": [step]}))
            self.assertIs(t.status, TaskStatus.FAILED, step)
            self.assertIn("PermissionDeniedError", t.error)
        self.assertFalse((self.root / "outside-folder").exists())
        self.assertEqual(self.backend.events_of("open_path"), [])
        self.assertEqual({e["category"] for e in s.audit.read() if e["event"] == "action_denied"}, {"path_policy"})

    async def test_everything_is_off_without_allowed_directories(self):
        s = self.build(allowed=False)
        t = await s.orchestrator.run_task(Task.from_dict({"goal": "x", "steps": [{"type": "make_folder", "path": str(self.root / "work" / "x")}]}))
        self.assertIs(t.status, TaskStatus.FAILED)
        self.assertIn("No allowed directories are configured", t.error)
        self.assertFalse((self.root / "work" / "x").exists())

    async def test_executables_are_denied_by_the_validator(self):
        s = self.build()
        (self.root / "work" / "tool.sh").write_text("echo hi")
        t = await s.orchestrator.run_task(Task.from_dict({"goal": "x", "steps": [{"type": "open_path", "path": str(self.root / "work" / "tool.sh")}]}))
        self.assertIn("cannot be opened", t.error)
        self.assertEqual(self.backend.events_of("open_path"), [])

    def test_path_parameters_are_validated(self):
        from core.errors import ActionValidationError
        for bad in ({"type": "list_dir"}, {"type": "list_dir", "path": ""}, {"type": "list_dir", "path": "a\x00b"},
                    {"type": "move_path", "src": "a"}, {"type": "make_folder", "path": 5}):
            with self.subTest(bad=bad), self.assertRaises(ActionValidationError):
                Action.from_dict(bad)


if __name__ == "__main__":
    unittest.main()
