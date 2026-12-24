"""The window. All media work is in core.py and runs on worker threads."""

from __future__ import annotations

import sys
import threading
from dataclasses import dataclass
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk  # noqa: E402

from . import APP_ID, SOURCE_URL, SUBBER_URL, __version__, core  # noqa: E402

CHANNEL_LABELS = {
    "center": "Center (dialogue)",
    "downmix": "Downmix of all channels",
    "left": "Left only",
    "right": "Right only",
}


@dataclass
class Job:
    row: FileRow
    track: core.AudioTrack
    output: Path
    channel_mode: str | None
    overwrite: bool = False


def _label_button(label: str, callback, *classes: str) -> Gtk.Button:
    button = Gtk.Button(label=label, halign=Gtk.Align.CENTER, css_classes=["pill", *classes])
    button.connect("clicked", lambda _b: callback())
    return button


class FileRow(Adw.ExpanderRow):
    """One source file, its tracks and what became of it."""

    def __init__(self, window: Window, path: Path):
        # use_markup first: a title given with it is still parsed as markup.
        super().__init__(use_markup=False)
        self.set_title(path.name)
        self.set_subtitle("Reading…")
        self.window = window
        self.path = path
        self.info: core.MediaInfo | None = None
        self.state = "reading"  # reading, ready, working, done, failed, unusable
        self.outputs: list[Path] = []
        self.checks: list[tuple[core.AudioTrack, Gtk.CheckButton]] = []
        self.channels: Adw.ComboRow | None = None
        self.modes: list[str | None] = [None]

        self.icon = Gtk.Image(visible=False)
        self.add_suffix(self.icon)
        self.show_button = Gtk.Button(icon_name="folder-open-symbolic", tooltip_text="Show in Files",
                                      valign=Gtk.Align.CENTER, css_classes=["flat"], visible=False)
        self.show_button.connect("clicked", lambda _b: window.show_in_files(self.outputs[0]))
        self.add_suffix(self.show_button)
        self.remove_button = Gtk.Button(icon_name="user-trash-symbolic", tooltip_text="Remove from the list",
                                        valign=Gtk.Align.CENTER, css_classes=["flat"])
        self.remove_button.connect("clicked", lambda _b: window.remove_row(self))
        self.add_suffix(self.remove_button)
        self.set_enable_expansion(False)

    def set_info(self, info: core.MediaInfo) -> None:
        self.info = info
        picked = core.pick_track(info, self.window.language)
        for track in info.tracks:
            check = Gtk.CheckButton(active=track is picked, valign=Gtk.Align.CENTER)
            check.connect("toggled", lambda _c: self.reset())
            detail = " · ".join(p for p in (track.codec.upper(), track.layout,
                                             "default" if track.default else "") if p)
            row = Adw.ActionRow(use_markup=False, activatable_widget=check)
            row.set_title(f"{track.index}: {track.title or track.language}")
            row.set_subtitle(f"{track.language} · {detail}" if track.title else detail)
            row.add_prefix(check)
            self.add_row(row)
            self.checks.append((track, check))

        # Only what every track can do, so the choice never fails for one of them.
        common = [m for m in core.CHANNEL_MODES if all(m in t.channel_modes for t in info.tracks)]
        self.modes = [None, *common]
        self.channels = Adw.ComboRow(title="Channels",
                                     subtitle="Automatic takes the center of a surround track, where the dialogue is",
                                     model=Gtk.StringList.new(["Automatic", *(CHANNEL_LABELS[m] for m in common)]))
        self.channels.connect("notify::selected", lambda *_a: self.reset())
        self.add_row(self.channels)
        self.set_enable_expansion(True)
        self.set_expanded(self.ambiguous)
        self.reset()
        self.window.update_languages()

    @property
    def ambiguous(self) -> bool:
        return len(core.candidates(self.info, self.window.language)) > 1

    def pick_again(self) -> None:
        """The audio language changed: choose the track as if the file was just added."""
        if self.info is None:
            return
        picked = core.pick_track(self.info, self.window.language)
        for track, check in self.checks:
            check.set_active(track is picked)
        self.set_expanded(self.ambiguous)
        self.reset()

    @property
    def tracks(self) -> list[core.AudioTrack]:
        return [t for t, check in self.checks if check.get_active()]

    @property
    def channel_mode(self) -> str | None:
        return self.modes[self.channels.get_selected()] if self.channels else None

    def reset(self) -> None:
        """Back to ready: an option changed, so an earlier result no longer matches it."""
        if self.info is None:
            return
        tracks = self.tracks
        if not tracks:
            text = "No track selected"
        elif len(tracks) > 1:
            text = f"{len(tracks)} tracks, one file each"
        else:
            text = tracks[0].describe()
            if self.ambiguous:
                text += " · several tracks, check the choice"
        self.set_state("ready", f"{core.format_duration(self.info.duration)} · {text}")

    def set_state(self, state: str, subtitle: str) -> None:
        self.state = state
        self.set_subtitle(subtitle)
        name, css = {
            "done": ("object-select-symbolic", "success"),
            "failed": ("dialog-warning-symbolic", "error"),
            "unusable": ("dialog-warning-symbolic", "error"),
        }.get(state, (None, None))
        self.icon.set_visible(name is not None)
        if name:
            self.icon.set_from_icon_name(name)
            self.icon.set_css_classes([css])
        self.show_button.set_visible(state == "done")
        self.window.update()


class Window(Adw.ApplicationWindow):
    def __init__(self, app: Adw.Application):
        super().__init__(application=app, title="SubberConverter", default_width=680, default_height=640,
                         width_request=360, height_request=360)
        self.rows: list[FileRow] = []
        self.folder: Path | None = None
        self.language: str | None = None  # None: whatever the file's default track is
        self.languages: list[str | None] = [None]
        self.cancel: threading.Event | None = None  # set while converting
        self.last_output: Path | None = None

        for name, callback in (("open", self.open_files), ("convert", self.start), ("get-subber", self.get_subber),
                               ("clear", self.clear)):
            action = Gio.SimpleAction.new(name, None)
            action.connect("activate", lambda _a, _p, cb=callback: cb())
            self.add_action(action)

        self.add_button = Gtk.Button(icon_name="list-add-symbolic", tooltip_text="Add Files", action_name="win.open")
        menu = Gio.Menu()
        section = Gio.Menu()
        section.append("Clear List", "win.clear")
        menu.append_section(None, section)
        section = Gio.Menu()
        section.append("Get Subber", "win.get-subber")
        section.append("About SubberConverter", "app.about")
        menu.append_section(None, section)
        header = Adw.HeaderBar()
        header.pack_start(self.add_button)
        header.pack_end(Gtk.MenuButton(icon_name="open-menu-symbolic", menu_model=menu, primary=True,
                                       tooltip_text="Main Menu"))

        self.banner = Adw.Banner(title="Next, open Subber and upload the .subber.flac file",
                                 button_label="Show in Files")
        self.banner.connect("button-clicked", lambda _b: self.show_in_files(self.last_output))

        self.stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE)
        self.stack.add_named(self._welcome(), "welcome")
        self.stack.add_named(self._list(), "list")

        self.progress = Gtk.ProgressBar(hexpand=True, valign=Gtk.Align.CENTER, show_text=True, visible=False)
        self.convert_button = Gtk.Button(label="Convert", hexpand=True, halign=Gtk.Align.CENTER,
                                         css_classes=["pill", "suggested-action"])
        self.convert_button.connect("clicked", lambda _b: self.start())
        self.cancel_button = Gtk.Button(label="Cancel", valign=Gtk.Align.CENTER, visible=False)
        self.cancel_button.connect("clicked", lambda _b: self.stop())
        self.bottom = Gtk.Box(spacing=12, margin_top=12, margin_bottom=12, margin_start=18, margin_end=18)
        for widget in (self.progress, self.convert_button, self.cancel_button):
            self.bottom.append(widget)

        view = Adw.ToolbarView(content=self.stack)
        view.add_top_bar(header)
        view.add_top_bar(self.banner)
        view.add_bottom_bar(self.bottom)
        self.toasts = Adw.ToastOverlay(child=view)
        self.set_content(self.toasts)

        drop = Gtk.DropTarget.new(Gdk.FileList, Gdk.DragAction.COPY)
        drop.connect("drop", self._on_drop)
        self.add_controller(drop)
        self.connect("close-request", self._on_close)
        self.update()

    # ------------------------------------------------------------ pages

    def _welcome(self) -> Gtk.Widget:
        buttons = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        buttons.append(_label_button("Open Files…", self.open_files, "suggested-action"))
        buttons.append(_label_button("Get Subber", self.get_subber))
        return Adw.StatusPage(
            icon_name=APP_ID,
            title="SubberConverter",
            description="A companion to Subber, which makes subtitles from audio.\n\n"
                        "Drop videos here to turn them into small audio files to upload to Subber. "
                        "Your videos stay on this computer.\n\n"
                        "Subber itself is installed separately, from GitHub.",
            child=buttons,
        )

    def _list(self) -> Gtk.Widget:
        self.files_group = Adw.PreferencesGroup(title="Files")
        output = Adw.PreferencesGroup(title="Output")
        self.language_row = Adw.ComboRow(title="Audio language", subtitle="Picks this track in every file that has it",
                                         model=Gtk.StringList.new(["Automatic"]), visible=False)
        self.language_handler = self.language_row.connect("notify::selected", lambda *_a: self._language_chosen())
        output.add(self.language_row)
        self.quality = Adw.ComboRow(
            title="Quality",
            subtitle="Choose source quality only to use vocal separation in Subber",
            model=Gtk.StringList.new(["Standard", "Source quality"]))
        self.quality.connect("notify::selected", lambda *_a: self._reset_all())
        output.add(self.quality)
        self.folder_row = Adw.ActionRow(use_markup=False, title="Save to", subtitle="Next to each video")
        self.folder_reset = Gtk.Button(icon_name="edit-undo-symbolic", tooltip_text="Save next to each video",
                                       valign=Gtk.Align.CENTER, css_classes=["flat"], visible=False)
        self.folder_reset.connect("clicked", lambda _b: self.set_folder(None))
        choose = Gtk.Button(label="Choose…", valign=Gtk.Align.CENTER)
        choose.connect("clicked", lambda _b: self.choose_folder())
        self.folder_row.add_suffix(self.folder_reset)
        self.folder_row.add_suffix(choose)
        output.add(self.folder_row)
        self.output_group = output

        page = Adw.PreferencesPage()
        page.add(self.files_group)
        page.add(output)
        return page

    def update(self) -> None:
        """Make every control match the state."""
        busy = self.cancel is not None
        ready = any(r.state in ("ready", "failed") and r.tracks for r in self.rows)
        self.stack.set_visible_child_name("list" if self.rows else "welcome")
        self.bottom.set_visible(bool(self.rows))
        self.add_button.set_visible(bool(self.rows))
        self.progress.set_visible(busy)
        self.cancel_button.set_visible(busy)
        self.convert_button.set_visible(not busy)
        self.convert_button.set_sensitive(ready)
        self.output_group.set_sensitive(not busy)
        self.lookup_action("open").set_enabled(not busy)
        self.lookup_action("clear").set_enabled(bool(self.rows) and not busy)
        self.lookup_action("convert").set_enabled(ready and not busy)
        for row in self.rows:
            row.remove_button.set_sensitive(not busy)
            for _track, check in row.checks:
                check.set_sensitive(not busy)
            if row.channels:
                row.channels.set_sensitive(not busy)
        self.banner.set_revealed(not busy and any(r.state == "done" for r in self.rows))

    # ------------------------------------------------------------ files

    def open_files(self) -> None:
        media = Gtk.FileFilter(name="Video and audio")
        media.add_mime_type("video/*")
        media.add_mime_type("audio/*")
        for suffix in ("mkv", "ts", "m2ts", "mka"):  # not always recognised by type
            media.add_suffix(suffix)
        every = Gtk.FileFilter(name="All files")
        every.add_pattern("*")
        filters = Gio.ListStore.new(Gtk.FileFilter)
        filters.append(media)
        filters.append(every)
        dialog = Gtk.FileDialog(title="Open Files", filters=filters)
        dialog.open_multiple(self, None, self._on_opened)

    def _on_opened(self, dialog, result) -> None:
        try:
            files = dialog.open_multiple_finish(result)
        except GLib.Error:
            return  # dismissed
        self.add_files([f.get_path() for f in files])

    def _on_drop(self, _target, value, _x, _y) -> bool:
        if self.cancel is not None:
            self.toast("Wait for the conversion to finish before adding files")
            return False
        self.add_files([f.get_path() for f in value.get_files()])
        return True

    def add_files(self, paths: list[str | None]) -> None:
        if None in paths:
            self.toast("Only files on this computer can be added")
        known = {r.path for r in self.rows}
        new = []
        for path in dict.fromkeys(Path(p).absolute() for p in paths if p):
            if path in known:
                continue
            row = FileRow(self, path)
            self.rows.append(row)
            self.files_group.add(row)
            new.append(row)
        self.update()
        if new:
            threading.Thread(target=self._probe, args=(new,), daemon=True).start()

    def _probe(self, rows: list[FileRow]) -> None:
        for row in rows:
            try:
                info = core.probe_source(row.path)
            except Exception as e:  # shown on the row
                GLib.idle_add(row.set_state, "unusable", str(e))
            else:
                GLib.idle_add(row.set_info, info)

    def remove_row(self, row: FileRow) -> None:
        self.rows.remove(row)
        self.files_group.remove(row)
        self.update_languages()
        self.update()

    def clear(self) -> None:
        for row in list(self.rows):
            self.remove_row(row)

    def update_languages(self) -> None:
        """Offer the languages of the listed files, when there is more than one."""
        found = {core.normalize_language(t.language) for r in self.rows if r.info for t in r.info.tracks}
        found.discard("und")
        if self.language:
            found.add(self.language)  # keep the choice while files come and go
        languages = [None, *sorted(found)]
        if languages != self.languages:
            self.languages = languages
            with self.language_row.handler_block(self.language_handler):
                self.language_row.set_model(Gtk.StringList.new(["Automatic", *languages[1:]]))
                self.language_row.set_selected(languages.index(self.language))
        self.language_row.set_visible(len(found) > 1 or self.language is not None)

    def _language_chosen(self) -> None:
        self.language = self.languages[self.language_row.get_selected()]
        for row in self.rows:
            row.pick_again()

    def _reset_all(self) -> None:
        for row in self.rows:
            row.reset()

    def choose_folder(self) -> None:
        Gtk.FileDialog(title="Save To").select_folder(self, None, self._on_folder)

    def _on_folder(self, dialog, result) -> None:
        try:
            self.set_folder(Path(dialog.select_folder_finish(result).get_path()))
        except (GLib.Error, TypeError):  # dismissed, or not a local folder
            return

    def set_folder(self, folder: Path | None) -> None:
        self.folder = folder
        self.folder_row.set_subtitle(str(folder) if folder else "Next to each video")
        self.folder_reset.set_visible(folder is not None)
        self._reset_all()

    # ------------------------------------------------------------ converting

    def start(self) -> None:
        jobs: list[Job] = []
        taken = {o for r in self.rows if r.state == "done" for o in r.outputs}
        for row in self.rows:
            if row.state not in ("ready", "failed"):
                continue
            tracks = row.tracks
            planned = [Job(row, t, core.output_path(row.path, self.folder, t if len(tracks) > 1 else None),
                           row.channel_mode) for t in tracks]
            if any(j.output in taken for j in planned):
                row.set_state("failed", "Another file in the list has the same output name. "
                                        "Convert it separately, to another folder.")
                continue
            taken.update(j.output for j in planned)
            jobs += planned
        existing = [j for j in jobs if j.output.exists()]
        if existing:
            self._ask_overwrite(jobs, existing)
        elif jobs:
            self._run(jobs)

    def _ask_overwrite(self, jobs: list[Job], existing: list[Job]) -> None:
        names = "\n".join(j.output.name for j in existing[:5])
        if len(existing) > 5:
            names += f"\nand {len(existing) - 5} more"
        dialog = Adw.AlertDialog(heading="Replace Existing Files?" if len(existing) > 1 else "Replace Existing File?",
                                 body=f"Already in the output folder:\n{names}")
        dialog.add_response("cancel", "Cancel")
        if len(jobs) > len(existing):
            dialog.add_response("skip", "Skip")
        dialog.add_response("replace", "Replace")
        dialog.set_response_appearance("replace", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_default_response("cancel")
        dialog.set_close_response("cancel")

        def answered(_dialog, response):
            if response == "replace":
                for job in existing:
                    job.overwrite = True
                self._run(jobs)
            elif response == "skip":
                self._run([j for j in jobs if j not in existing])

        dialog.connect("response", answered)
        dialog.present(self)

    def _run(self, jobs: list[Job]) -> None:
        self.cancel = threading.Event()
        self.progress.set_fraction(0)
        self.progress.set_text("Starting…")
        for job in jobs:
            job.row.outputs = []
        mode = core.OUTPUT_MODES[self.quality.get_selected()]
        self.update()
        threading.Thread(target=self._work, args=(jobs, mode, self.cancel), daemon=True).start()

    def _work(self, jobs: list[Job], mode: str, cancel: threading.Event) -> None:
        by_row: dict[FileRow, list[Job]] = {}
        for job in jobs:
            by_row.setdefault(job.row, []).append(job)
        before = 0  # jobs of the rows already dealt with
        for row, row_jobs in by_row.items():
            GLib.idle_add(row.set_state, "working", "Converting…")
            results = []
            try:
                for number, job in enumerate(row_jobs, before):
                    def report(fraction, number=number, name=row.path.name):
                        GLib.idle_add(self._show_progress, (number + fraction) / len(jobs), name)

                    results.append(core.convert(
                        row.path, job.output, track_index=job.track.index, channel_mode=job.channel_mode,
                        mode=mode, overwrite=job.overwrite, on_progress=report, cancel=cancel))
            except core.Cancelled:
                GLib.idle_add(row.reset)
                break
            except Exception as e:  # shown on the row; the other files go on
                GLib.idle_add(row.set_state, "failed", str(e))
            else:
                GLib.idle_add(self._row_done, row, results)
            before += len(row_jobs)
        GLib.idle_add(self._finished)

    def _show_progress(self, fraction: float, name: str) -> None:
        self.progress.set_fraction(fraction)
        self.progress.set_text(f"{fraction:.0%} · {name if len(name) <= 40 else name[:39] + '…'}")

    def _row_done(self, row: FileRow, results: list[core.Result]) -> None:
        row.outputs = [r.path for r in results]
        self.last_output = row.outputs[0]
        lines = [f"{r.path.name} · {core.format_size(r.size)} · {core.format_duration(r.duration)}" for r in results]
        for r in results:
            lines += r.warnings
        row.set_state("done", "\n".join(lines))

    def _finished(self) -> None:
        self.cancel = None
        self.update()
        if not self.is_active() and any(r.state == "done" for r in self.rows):
            note = Gio.Notification.new("Conversion finished")
            note.set_body("The audio is ready to upload to Subber.")
            self.get_application().send_notification("finished", note)

    def stop(self) -> None:
        if self.cancel is not None:
            self.cancel.set()
            self.progress.set_text("Cancelling…")

    def _on_close(self, _window) -> bool:
        if self.cancel is None:
            return False
        dialog = Adw.AlertDialog(heading="Stop Converting?", body="The file being converted will not be saved.")
        dialog.add_response("continue", "Keep Converting")
        dialog.add_response("stop", "Stop and Close")
        dialog.set_response_appearance("stop", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_close_response("continue")

        def answered(_dialog, response):
            if response == "stop":
                self.stop()
                GLib.timeout_add(50, self._close_when_stopped)

        dialog.connect("response", answered)
        dialog.present(self)
        return True

    def _close_when_stopped(self) -> bool:
        if self.cancel is not None:
            return GLib.SOURCE_CONTINUE  # the worker is removing its unfinished file
        self.close()
        return GLib.SOURCE_REMOVE

    # ------------------------------------------------------------ helpers

    def toast(self, text: str) -> None:
        self.toasts.add_toast(Adw.Toast(title=GLib.markup_escape_text(text)))

    def show_in_files(self, path: Path) -> None:
        def done(launcher, result):
            try:
                launcher.open_containing_folder_finish(result)
            except GLib.Error:
                self.toast(f"Could not open {path.parent}")

        Gtk.FileLauncher.new(Gio.File.new_for_path(str(path))).open_containing_folder(self, None, done)

    def get_subber(self) -> None:
        def done(launcher, result):
            try:
                launcher.launch_finish(result)
            except GLib.Error:
                self.toast(f"Could not open {SUBBER_URL}")

        Gtk.UriLauncher.new(SUBBER_URL).launch(self, None, done)


class Application(Adw.Application):
    def __init__(self):
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.HANDLES_OPEN)

    def do_startup(self):
        Adw.Application.do_startup(self)
        icons = Path(__file__).resolve().parent.parent / "data" / "icons"
        if icons.is_dir():  # run from a checkout, where the icon is not installed
            Gtk.IconTheme.get_for_display(Gdk.Display.get_default()).add_search_path(str(icons))
        for name, callback, keys in (("about", self._about, []), ("quit", self._quit, ["<Control>q"])):
            action = Gio.SimpleAction.new(name, None)
            action.connect("activate", lambda _a, _p, cb=callback: cb())
            self.add_action(action)
            self.set_accels_for_action(f"app.{name}", keys)
        self.set_accels_for_action("win.open", ["<Control>o"])
        self.set_accels_for_action("win.convert", ["<Control>Return"])
        self.set_accels_for_action("window.close", ["<Control>w"])

    def _window(self) -> Window:
        return self.get_active_window() or Window(self)

    def do_activate(self):
        self._window().present()

    def do_open(self, files, _count, _hint):
        window = self._window()
        window.present()
        if window.cancel is not None:
            window.toast("Wait for the conversion to finish before adding files")
        else:
            window.add_files([f.get_path() for f in files])

    def _quit(self) -> None:
        window = self.get_active_window()
        if window:
            window.close()  # asks first while converting
        else:
            self.quit()

    def _about(self) -> None:
        about = Adw.AboutDialog(
            application_name="SubberConverter", application_icon=APP_ID, version=__version__,
            developer_name="Digitalku", license_type=Gtk.License.GPL_3_0,
            comments="A companion to Subber. It turns videos into small audio files to upload to Subber, "
                     "which is installed separately.",
            website="https://flatpak.digitalku.com/apps/subberconverter/")
        about.add_link("Get Subber", SUBBER_URL)
        about.add_link("Source Code", SOURCE_URL)
        about.present(self.get_active_window())


def main() -> int:
    GLib.set_application_name("SubberConverter")
    return Application().run(sys.argv)
