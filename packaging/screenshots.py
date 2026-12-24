#!/usr/bin/python3
"""Take the metainfo's screenshots into docs/screenshots.

    packaging/screenshots.py

Makes demo media in scratch/, and runs the window from this checkout in a
headless GNOME Shell with its own D-Bus session and settings, so nothing of the
desktop it runs on shows up in them.
"""

import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WORK = ROOT / "scratch" / "screenshots"
MEDIA = WORK / "media"
OUT = ROOT / "docs" / "screenshots"
SIZE = 1000, 760

# name, seconds, [(language, title, channels)]
DEMO = [
    ("Harbour Lights (2023).mkv", 6126, [("jpn", "Original 5.1", 6), ("eng", "English dub", 2), ("eng", "Director commentary", 2)]),
    ("Paper Lanterns (2021).mkv", 5474, [("kor", "", 6)]),
    ("Interview with the Chef.mp4", 1518, [("eng", "", 2)]),
]


def make_media() -> None:
    MEDIA.mkdir(parents=True, exist_ok=True)
    for name, seconds, tracks in DEMO:
        path = MEDIA / name
        if path.exists():
            continue
        cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
               "-f", "lavfi", "-i", f"color=c=navy:s=64x64:r=1:d={seconds}",
               "-f", "lavfi", "-i", f"sine=frequency=220:duration={seconds}:sample_rate=48000", "-map", "0"]
        for i, (language, title, channels) in enumerate(tracks):
            cmd += ["-map", "1", f"-ac:a:{i}", str(channels),
                    f"-metadata:s:a:{i}", f"language={language}", f"-metadata:s:a:{i}", f"title={title}"]
        subprocess.run([*cmd, "-c:v", "libx264", "-c:a", "aac" if name.endswith("mp4") else "ac3", str(path)], check=True)


def headless() -> None:
    """Inside dbus-run-session: start the shell, then the window in it."""
    socket = Path(os.environ["XDG_RUNTIME_DIR"]) / "wayland-0"
    with open(WORK / "shell.log", "w") as log:
        shell = subprocess.Popen(["gnome-shell", "--headless", "--wayland", "--no-x11", "--virtual-monitor", "1440x900"],
                                 stdout=log, stderr=log)
        try:
            for _ in range(75):
                if socket.exists():
                    break
                time.sleep(0.2)
            subprocess.run(["gsettings", "set", "org.gnome.desktop.interface", "accent-color", "blue"])
            subprocess.run([sys.executable, __file__, "window"], timeout=90, check=True,
                           env={**os.environ, "WAYLAND_DISPLAY": "wayland-0", "GDK_BACKEND": "wayland"})
        finally:
            shell.terminate()
            shell.wait()


def window() -> None:
    sys.path.insert(0, str(ROOT))
    from subberconverter import gui
    from gi.repository import Gio, GLib, Gtk

    app = gui.Application()
    app.set_flags(Gio.ApplicationFlags.NON_UNIQUE)
    failed = []

    def shot(w, name):
        snapshot = Gtk.Snapshot()
        Gtk.WidgetPaintable.new(w).snapshot(snapshot, w.get_width(), w.get_height())
        w.get_renderer().render_texture(snapshot.to_node(), None).save_to_png(str(OUT / f"{name}.png"))

    def steps(w):
        w.set_default_size(*SIZE)
        w.set_focus_visible(False)
        yield 1500
        shot(w, "welcome")
        w.add_files([str(MEDIA / name) for name, _s, _t in DEMO])
        yield 1500
        shot(w, "files")
        for row in w.rows:
            row.set_expanded(False)
        w.start()
        while w.cancel and w.progress.get_fraction() < 0.4:
            yield 30
        shot(w, "converting")
        while w.cancel:
            yield 100
        yield 800
        shot(w, "done")
        app.quit()

    def begin(_app):
        g = steps(app.get_active_window())

        def advance():
            try:
                GLib.timeout_add(next(g), advance)
            except StopIteration:
                pass
            except Exception as e:
                failed.append(e)
                app.quit()
            return False

        advance()

    app.connect_after("activate", begin)
    app.run([])
    if failed:
        raise failed[0]


def main() -> None:
    make_media()
    for old in MEDIA.glob("*.subber.flac"):
        old.unlink()
    OUT.mkdir(parents=True, exist_ok=True)
    runtime = Path(f"/run/user/{os.getuid()}/subberconverter-shots")
    runtime.mkdir(mode=0o700, exist_ok=True)
    env = {k: v for k, v in os.environ.items()
           if k not in ("DBUS_SESSION_BUS_ADDRESS", "DISPLAY", "WAYLAND_DISPLAY")}
    env["XDG_RUNTIME_DIR"] = str(runtime)
    for kind in ("CONFIG", "DATA", "CACHE", "STATE"):
        folder = WORK / kind.lower()
        folder.mkdir(exist_ok=True)
        env[f"XDG_{kind}_HOME"] = str(folder)
    subprocess.run(["dbus-run-session", "--", sys.executable, __file__, "headless"], env=env, check=True)
    for mount in ("doc", "gvfs"):  # left behind by the session's portals
        subprocess.run(["fusermount3", "-u", "-z", str(runtime / mount)], stderr=subprocess.DEVNULL)
    print(*sorted(OUT.glob("*.png")), sep="\n")


if __name__ == "__main__":
    {"headless": headless, "window": window}.get(sys.argv[1] if len(sys.argv) > 1 else "", main)()
