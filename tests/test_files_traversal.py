"""FILES: a folder downloaded from a Linux box must never write outside its
destination on Windows, whatever names the box hands back. Fake backends only."""
import os, sys, threading
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "lanes"))
import files_engine as fe

EVIL = [r"..\..\AppData\Roaming\Microsoft\Windows\Start Menu\Programs\Startup\x.bat",
        r"C:\Windows\Temp\x.exe", "notes.txt:hidden", "trail. ", "ok.txt"]


class Remote(fe.Backend):
    sep = "/"
    def lstat(self, p):
        return {"name": p.rsplit("/", 1)[-1], "dir": p == "/srv/show",
                "link": False, "size": 1, "mtime": 0}
    def listdir(self, p):
        return [{"name": n, "dir": False, "link": False, "size": 1, "mtime": 0}
                for n in EVIL]


class Win(fe.Backend):
    sep = "\\"
    def home(self):
        return "C:\\Users\\u"


def test_nested_remote_names_cannot_escape():
    job = type("J", (), {"cancel": threading.Event()})()
    ops, _, skipped = fe._plan(job, Remote(), [("/srv/show", "show")], Win(),
                               "C:\\Users\\u\\Downloads")
    root = "C:\\Users\\u\\Downloads\\show"
    dsts = [o[2] for o in ops]
    assert dsts == [root, root + "\\ok.txt"], dsts
    assert skipped == 4


if __name__ == "__main__":
    test_nested_remote_names_cannot_escape()
    print("ok")
