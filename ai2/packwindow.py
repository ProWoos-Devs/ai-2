"""Desktop entry for managing Knowledge Packs and creating them from local documents."""
from __future__ import annotations

import errno
from pathlib import Path
import re
import subprocess
import threading

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, GdkPixbuf, Gio, GLib, Gtk, Pango

from . import about, doc, i18n, ownwifi, pack, packbrowse, packcontents, packcreator, packsearch, runtime, webshare
from .detect import detect
from .i18n import tr
from .models import RAM_HEADROOM_MIB

LOOK_EVERY = 5      # seconds between looks at what is shared and at the network, while sharing


BACK = "go-previous-symbolic"
LANGUAGE_BUTTONS = 4    # with more languages than this a list to choose from, so that it fits the window
SLOW = 4                # seconds of searching until the window says that the topics can be read meanwhile
READ, DOWNLOAD, AVAILABLE, CANCEL = "read", "download", "available", "cancel"   # answers about a missing search model


def icon(name, size=Gtk.IconSize.BUTTON):
    """From the icon set of the desktop, None where it has no such icon."""
    return Gtk.Image.new_from_icon_name(name, size) if Gtk.IconTheme.get_default().has_icon(name) else None


def button(label, action, symbol=None, main=False):
    """At its own width. `main` is the one that does what the page is for."""
    widget = Gtk.Button.new_with_label(label)
    widget.set_halign(Gtk.Align.START)
    image = icon(symbol) if symbol else None
    if image:
        image.set_margin_end(5)
        widget.set_image(image)
        widget.set_always_show_image(True)
    if main:
        widget.get_style_context().add_class("suggested-action")
    widget.connect("clicked", lambda *_: action())
    return widget


def picture(png):
    """The image, None when it cannot be read."""
    try:
        loader = GdkPixbuf.PixbufLoader()
        loader.write(png)
        loader.close()
        pixbuf = loader.get_pixbuf()
    except GLib.Error:
        return None
    return Gtk.Image.new_from_pixbuf(pixbuf) if pixbuf else None


RUNNING, DONE, FAILED, CANCELED = "running", "done", "failed", "canceled"
PROGRESS = re.compile(r"^\d+ MB\s+\d+%")      # a line of `ai-2 model pull` that says how far it is


class Download:
    """Search models on their way to this computer, one after the other."""
    def __init__(self, models, waiters):
        self.models, self.waiters = list(models), waiters
        self.taken = 0                      # how many of them the worker has taken up
        self.process, self.cancelled, self.state = None, False, RUNNING


def scroll(widget, height):
    pane = Gtk.ScrolledWindow()
    pane.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
    pane.set_min_content_height(height)
    pane.add(widget)
    return pane


class PackWindow(Gtk.Window):
    def __init__(self, create=False):
        super().__init__(title=tr("Knowledge Packs"))
        self.set_default_size(620, 560)
        self.set_border_width(14)
        self.connect("delete-event", self.closing)
        self.connect("destroy", lambda *_: Gtk.main_quit())
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.add(outer)
        self.page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.pane = scroll(self.page, 180)
        outer.pack_start(self.pane, True, True, 0)
        self.status = Gtk.Label(xalign=0, selectable=True, wrap=True)
        self.status.set_max_width_chars(70)
        outer.pack_start(self.status, False, False, 0)
        self.bar = Gtk.ProgressBar()
        self.bar.set_no_show_all(True)
        outer.pack_start(self.bar, False, False, 0)
        # Outside the page, which waits disabled while a question is searched: reading needs no search model.
        self.read_button = button(tr("Read now"), lambda: self.read_action(), "view-list-symbolic")
        self.read_button.set_no_show_all(True)
        outer.pack_start(self.read_button, False, False, 0)
        self.cancel_button = button(tr("Cancel"), self.cancel)
        outer.pack_start(self.cancel_button, False, False, 0)
        self.cancel_button.set_no_show_all(True)
        # A search model that is being downloaded, on every page: reading goes on above it.
        self.download = None
        self.download_row = Gtk.Box(spacing=8)
        self.download_line = Gtk.Label(xalign=0, wrap=True)
        self.download_line.set_max_width_chars(40)
        self.download_retry = button(tr("Try again"), self.retry_download, "view-refresh-symbolic")
        self.download_cancel = button(tr("Cancel download"), self.cancel_download, "process-stop-symbolic")
        self.download_row.pack_start(self.download_line, True, True, 0)
        for widget in (self.download_retry, self.download_cancel):
            self.download_row.pack_start(widget, False, False, 0)
            widget.set_no_show_all(True)
        self.download_line.show()
        self.download_row.set_no_show_all(True)
        outer.pack_start(self.download_row, False, False, 0)
        self.stop_button = button(tr("Stop sharing"), self.stop_sharing,    # always in sight while sharing
                                  "media-playback-stop-symbolic")
        self.stop_button.set_no_show_all(True)
        outer.pack_start(self.stop_button, False, False, 0)
        self.busy = self.cancelled = self.close_after = self.pulsing = False
        self.process = None
        self.lookup = 0                     # the number of the last question searched, see search()
        self.waiting = None                 # that number while the page waits for its passages
        self.lookups = 0                    # searches still at work, also those nobody waits for any more
        self.one_search = threading.Lock()  # one after the other: two would start the search model twice
        self.read_action = lambda: None
        self.language_pick = None                       # the search's list of languages
        self.refused = set()                # search models done without (Read now, Search available packs)
        self.returning = None               # what waits to scroll a page back to its place
        self.language = ""                  # the list of Knowledge Packs shows this one only, "" is all
        self.asked_of = webshare.Choice()   # the language and category last chosen for a question
        self.sharing = self.wifi = self.starting = None         # webshare.Sharing while the Knowledge Packs are shared
        if create:
            self.editor()
        else:
            self.home()
        self.show_all()

    def clear(self, heading, shown=False):
        if self.waiting:
            self.end_wait()                 # another page: the search may end, it no longer shows anything
        if self.download and self.download.state == DONE:
            self.download_row.hide()        # said once, on the page where it ended
        if self.returning:
            self.page.disconnect(self.returning)
            self.returning = None
        for child in self.page.get_children():
            child.destroy()
        self.pane.get_vadjustment().set_value(0)            # a new page begins at its top
        self.status.set_text("")
        self.set_title(heading)
        if shown:
            self.heading(heading, "x-large")

    def back_to(self, place):
        """Scrolls a page just built again to where it was left, once it is laid out: before
        that it has no height to scroll in."""
        def laid_out(*_):
            self.page.disconnect(self.returning)
            self.returning = None
            GLib.idle_add(self.pane.get_vadjustment().set_value, place)
        self.returning = self.page.connect("size-allocate", laid_out)

    def line(self, text):
        return self.add_to_page(Gtk.Label(xalign=0, wrap=True, max_width_chars=70, label=text))

    def row(self, *widgets):
        box = self.add_to_page(Gtk.Box(spacing=8))
        for widget in widgets:
            box.pack_start(widget, False, False, 0)
        return box

    def add_to_page(self, widget, expand=False):
        self.page.pack_start(widget, expand, expand, 0)
        return widget

    def field(self, label, widget):
        caption = Gtk.Label(label=label, xalign=0)
        caption.set_mnemonic_widget(widget)
        widget.get_accessible().set_name(label)
        self.add_to_page(caption)
        return self.add_to_page(widget)

    def message(self, text, confirm=False):
        kind = Gtk.MessageType.QUESTION if confirm else Gtk.MessageType.WARNING
        dialog = Gtk.MessageDialog(transient_for=self, modal=True, message_type=kind,
                                   buttons=Gtk.ButtonsType.OK_CANCEL if confirm else Gtk.ButtonsType.CLOSE)
        dialog.set_property("text", text[:4000])
        if confirm:
            dialog.set_default_response(Gtk.ResponseType.CANCEL)
        answer = dialog.run()
        dialog.destroy()
        return answer == Gtk.ResponseType.OK

    def choose(self, title, action, patterns=(), multiple=False, name=None):
        label = tr("Save") if action == Gtk.FileChooserAction.SAVE else tr("Choose")
        dialog = Gtk.FileChooserDialog(title=title, transient_for=self, modal=True, action=action)
        dialog.add_buttons(tr("Cancel"), Gtk.ResponseType.CANCEL, label, Gtk.ResponseType.OK)
        dialog.set_select_multiple(multiple)
        if name:
            dialog.set_current_name(name)
            dialog.set_do_overwrite_confirmation(True)
        if action == Gtk.FileChooserAction.OPEN and not patterns:
            documents = Gtk.FileFilter()
            documents.set_name(tr("PDF and text documents"))
            for mime in ("application/pdf", "text/plain"):
                documents.add_mime_type(mime)
            for suffix in doc.TEXT_SUFFIXES:
                documents.add_pattern("*" + suffix)
            dialog.add_filter(documents)
            any_file = Gtk.FileFilter()
            any_file.set_name(tr("All files"))
            any_file.add_pattern("*")
            dialog.add_filter(any_file)
        if patterns:
            filt = Gtk.FileFilter()
            filt.set_name(title)
            for pattern in patterns:
                filt.add_pattern(pattern)
            dialog.add_filter(filt)
        result = dialog.get_filenames() if dialog.run() == Gtk.ResponseType.OK else []
        dialog.destroy()
        return result

    def cancel(self):
        self.cancelled = True
        if self.process and self.process.poll() is None:
            self.process.terminate()

    def started(self, process):
        self.process = process
        if self.cancelled:
            process.terminate()

    def closing(self, *_):
        self.end_sharing()
        if self.starting:
            self.starting.cancel()
        if self.wifi:
            self.wifi.cancel()
        if self.wifi and not self.busy:
            self.job(tr("Ending the Wi-Fi network…"), self.wifi.stop, lambda _: None)
        if self.at_work():
            self.close_after = True
            if self.busy and self.cancel_button.get_visible():
                self.cancel()
            self.cancel_download()          # nothing is downloaded for a window that is closed
        return self.at_work()

    def at_work(self):
        """Something that the window waits for before it goes."""
        return self.busy or bool(self.lookups) or self.downloading() is not None

    def downloading(self):
        """The download of search models that is under way, or None."""
        return self.download if self.download and self.download.state == RUNNING else None

    def coming(self):
        """The ids of the search models that the download under way brings."""
        download = self.downloading()
        return {m["id"] for m in download.models} if download and not download.cancelled else set()

    def download_models(self, models, then=None):
        """Downloads search models one after the other, whatever page is shown meanwhile, with
        a line that says so and a button that stops it. One download at a time: models asked
        for while it runs follow it. `then(error)` is called when it ends, with None, the
        error's text or CANCELED, and returns True when its page has said so itself."""
        download = self.downloading()
        if download:
            download.models += [m for m in models if m["id"] not in {q["id"] for q in download.models}]
            if then:
                download.waiters.append(then)
            return
        download = self.download = Download(models, [then] if then else [])
        self.download_line.set_text(tr("Downloading the search model…"))
        self.download_retry.hide()
        self.download_cancel.set_sensitive(True)
        self.download_cancel.show()
        self.download_row.show()
        self.download_work(download)

    def download_work(self, download):
        def report(line):
            def show():
                if self.download is download and download.state == RUNNING and not download.cancelled:
                    self.download_line.set_text(tr("Downloading the search model…") + "  " + line[:60])
                return False
            if PROGRESS.match(line):
                GLib.idle_add(show)

        def started(process):
            download.process = process
            if download.cancelled:          # canceled while this one was starting
                process.terminate()

        def worker():
            error = None
            try:
                while download.taken < len(download.models) and not download.cancelled:
                    model = download.models[download.taken]
                    download.taken += 1
                    if runtime.find_model_file(model["file"]) is None:
                        packcreator.run_cli(["model", "pull", model["id"]], report=report, started=started)
            except Exception as exc:
                details = exc.stderr if isinstance(exc, subprocess.CalledProcessError) else str(exc)
                error = details or str(exc) or type(exc).__name__
            GLib.idle_add(self.download_ended, download, error)
        threading.Thread(target=worker, daemon=True).start()

    def download_ended(self, download, error):
        download.process = None
        if not error and not download.cancelled and download.taken < len(download.models) and not self.close_after:
            self.download_work(download)    # asked for while the last one ended
            return False
        waiters, download.waiters = download.waiters, []
        download.state = CANCELED if download.cancelled else FAILED if error else DONE
        if self.close_after:
            if not self.at_work():
                self.destroy()
            return False
        told = [then for then in waiters if then(CANCELED if download.cancelled else error)]
        if self.download is not download:   # a page that heard of it has started another
            return False
        self.download_cancel.hide()
        if download.cancelled or told:
            self.download_row.hide()        # its page says the rest
        elif error:
            self.download_line.set_text(tr("The download failed."))
            self.download_retry.show()
        else:
            self.download_line.set_text(tr("The search model is downloaded."))
        return False

    def cancel_download(self):
        """Stops the transfer under way and the ones that would follow it. What was received
        stays in its unfinished file, which a later download goes on from."""
        download = self.downloading()
        if not download or download.cancelled:
            return
        download.cancelled = True
        self.download_cancel.set_sensitive(False)
        process = download.process
        if process and process.poll() is None:
            process.terminate()

            def kill():
                if process.poll() is None:
                    process.kill()
                return False
            GLib.timeout_add_seconds(3, kill)

    def retry_download(self):
        if self.download and self.download.state == FAILED:
            self.download_models(self.download.models)

    def job(self, status, work, finished, cancellable=False, bar=False, closed=None):
        """`closed` gets the result instead of `finished` when the window was closed meanwhile.
        When it returns True there is more to do first, and it sees to the closing."""
        if self.waiting:
            self.end_wait()
        self.busy, self.cancelled, self.process = True, False, None
        self.page.set_sensitive(False)
        self.status.set_text(status)
        self.cancel_button.set_visible(cancellable)
        self.bar.set_visible(bar)
        self.pulsing = bar
        if bar:
            # nothing to measure yet (the model loads, the documents are read): show it is alive
            self.bar.set_fraction(0)
            GLib.timeout_add(150, self.pulse)

        def complete(result, error):
            self.process, self.busy = None, False
            self.page.set_sensitive(True)
            self.cancel_button.hide()
            self.pulsing = False
            self.bar.hide()
            if self.close_after:
                if not (closed and not error and closed(result)) and not self.at_work():
                    self.destroy()          # a search still at work closes the window when it ends
            elif error:
                self.status.set_text(tr("Canceled.") if self.cancelled else tr("Please check the details and try again."))
                if not self.cancelled:
                    self.message(error)
            else:
                self.status.set_text("")
                finished(result)
            return False

        def worker():
            try:
                result = work()
            except Exception as exc:
                details = exc.stderr if isinstance(exc, subprocess.CalledProcessError) else str(exc)
                GLib.idle_add(complete, None, details or str(exc))
            else:
                GLib.idle_add(complete, result, None)

        threading.Thread(target=worker, daemon=True).start()

    def progress(self, line):
        GLib.idle_add(self.status.set_text, line[:260])

    def pulse(self):
        if self.pulsing:
            self.bar.pulse()
        return self.pulsing

    def index_progress(self, info):
        """From the worker thread: how far the import is, on the bar and in words.
        Until the first parts are back the bar keeps pulsing, so the start (the
        search model loading, the first batch, about 40 s on a 2011 laptop) does
        not look stuck (Rafael, 2026-11-26)."""
        text = tr("Document {n} of {count}: {name}").format(n=info["document"], count=info["documents"],
                                                            name=info["name"])
        started = info["done"] > 0 or info["document"] > 1
        if info["minutes"] is not None:
            text += "\n" + tr("{done} of {total} parts, about {minutes} min left for this document").format(
                done=info["done"], total=info["total"], minutes=info["minutes"])
        else:
            text += "\n" + tr("{total} parts, starting…").format(total=info["total"])

        def show():
            if self.busy:
                self.status.set_text(text)
                if started:
                    self.pulsing = False
                    self.bar.set_fraction(info["fraction"])
            return False
        GLib.idle_add(show)

    def download_progress(self, line):
        """Only the search model's download is worth a raw line; the import has its own words."""
        if line.startswith("Downloading ") or re.match(r"\d+ MB\s", line):
            GLib.idle_add(self.status.set_text, line[:260])

    def heading(self, text, size="medium"):
        label = Gtk.Label(xalign=0, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR)
        label.set_markup(f"<span size='{size}' weight='bold'>" + GLib.markup_escape_text(text) + "</span>")
        label.set_margin_top(6)
        return self.add_to_page(label)

    def choices(self, rows):
        """Large buttons below each other: an icon, what it does and one line about it."""
        for symbol, title, about_it, action in rows:
            widget = Gtk.Button()
            widget.connect("clicked", lambda _, a=action: a())
            line = Gtk.Box(spacing=14)
            line.set_border_width(8)
            image = icon(symbol, Gtk.IconSize.DIALOG)
            if image:
                line.pack_start(image, False, False, 0)
            words = Gtk.Label(xalign=0, wrap=True, max_width_chars=60)
            words.set_markup("<b>" + GLib.markup_escape_text(title) + "</b>\n" + GLib.markup_escape_text(about_it))
            line.pack_start(words, True, True, 0)
            widget.add(line)
            widget.get_accessible().set_name(title)
            widget.get_accessible().set_description(about_it)
            self.add_to_page(widget)

    def listing(self, rows):
        """Rows of (title, details, button or None), each button at its own
        width on the right, in a framed list like a file manager's."""
        box = Gtk.ListBox()
        box.set_selection_mode(Gtk.SelectionMode.NONE)
        for title, details, action in rows:
            line = Gtk.Box(spacing=8)
            line.set_border_width(6)
            words = Gtk.Label(xalign=0, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR)
            words.set_markup(GLib.markup_escape_text(title) + "\n<small>" + GLib.markup_escape_text(details)
                             + "</small>")
            line.pack_start(words, True, True, 0)
            if action is not None:
                action.set_valign(Gtk.Align.CENTER)
                line.pack_end(action, False, False, 0)
            box.add(line)
        frame = Gtk.Frame()
        frame.add(box)
        frame.show_all()
        return self.add_to_page(frame)

    def home(self, focus=None, asked=""):
        self.open_buttons = {}
        self.clear(tr("Knowledge Packs"))
        sources = packsearch.Sources()
        if sources.packs():
            # What was last chosen for a question. Choosing a language for the list below sets it here too.
            question = self.search_box(sources.packs(), asked, self.asked_of)
        # Buttons at their own width, in one row where they fit (Rafael, 2026-11-26: not across the
        # whole window). Short, as the window names the Knowledge Packs already; pointing at one says it in full.
        actions = Gtk.FlowBox()
        actions.set_selection_mode(Gtk.SelectionMode.NONE)
        actions.set_homogeneous(False)
        actions.set_max_children_per_line(4)
        for label, about_it, action, symbol in (
                (tr("Create"), tr("Create a Knowledge Pack"), self.editor, "document-new-symbolic"),
                (tr("Install from a file"), tr("Install a Knowledge Pack from a file"), self.install,
                 "document-open-symbolic"),
                (tr("Browse and update"), tr("Browse and update community Knowledge Packs"), self.browse,
                 "folder-download-symbolic"),
                (tr("Share"), tr("Share Knowledge Packs"), self.share_choice, "network-workgroup-symbolic")):
            widget = button(label, action, symbol)
            widget.set_tooltip_text(about_it)
            widget.get_accessible().set_name(about_it)
            actions.add(widget)
        self.add_to_page(actions)

        self.heading(tr("Installed Knowledge Packs"), "large")
        packs = webshare.installed()
        newer = [str(e.get("title") or e["id"]) for e in packbrowse.outdated()]
        if newer:
            self.line(tr("Newer versions, under “Browse and update”: {names}").format(names=", ".join(newer)))
        if packs:
            self.installed(packs)
        else:
            self.line(tr("No Knowledge Packs are installed. “Browse and update” shows the ones you can get."))

        collections = packcreator.private_collections()
        if collections:
            self.heading(tr("My private collections"), "large")
            self.listing([(details["title"], name,
                           button(tr("Open collection"), lambda n=name, d=details: self.ready(n, d),
                                  "document-open-symbolic"))
                          for name, details in collections.items()])
        self.page.show_all()
        if focus in self.open_buttons:
            self.open_buttons[focus].grab_focus()
        elif sources.packs():
            question.grab_focus()

    def search_box(self, packs, asked, choice):
        """The question with the lists of the shared pages to narrow it, each
        left out where there is nothing to choose."""
        self.heading(tr("Search Knowledge Packs"), "large")
        question = Gtk.Entry(text=asked, max_length=webshare.MAX_QUESTION)
        question.set_placeholder_text(tr("Type a question"))
        question.get_accessible().set_name(tr("Search Knowledge Packs"))
        choice = webshare.offered(choice, packs)
        picks = {}

        def chosen():
            return webshare.Choice(**{part: "" if pick.get_active_id() == "all" else pick.get_active_id()
                                      for part, pick in picks.items()})

        def search():
            text = question.get_text().strip()
            if text:
                self.search(text, chosen())

        def titles():
            text = question.get_text().strip()
            if text:
                self.find_titles(text, chosen())
        question.connect("activate", lambda *_: search())           # Enter asks the question, as before
        finder = button(tr("Find in titles"), titles, "edit-find-symbolic")
        finder.set_tooltip_text(tr("Also searches terms supplied by the author."))
        line = self.row(question, button(tr("Search"), search, "system-search-symbolic", main=True), finder)
        line.set_child_packing(question, True, True, 0, Gtk.PackType.START)
        for part, label, everything, options in (
                ("language", tr("Language"), tr("All languages"),
                 [(code, webshare.language_name(code)) for code in webshare.languages_of(packs)]),
                ("category", tr("Category"), tr("All categories"),
                 [(code, packsearch.category_name(code, i18n._lang())) for code in webshare.categories_of(packs)])):
            if len(options) < 2:
                continue
            pick = picks[part] = Gtk.ComboBoxText()
            for code, name in [("all", everything), *options]:
                pick.append(code, name)
            if not pick.set_active_id(getattr(choice, part) or "all"):
                pick.set_active_id("all")               # the last one of its kind was removed
            pick.get_accessible().set_name(label)
            for cell in pick.get_cells():               # a long category must not widen the window
                cell.set_property("ellipsize", Pango.EllipsizeMode.END)
                cell.set_property("width-chars", 22)
        if picks:
            self.row(*picks.values())
        self.language_pick = picks.get("language")

        def keep(*_):
            self.asked_of = chosen()
        for pick in picks.values():                     # kept for the way back to this box from a topic or a list
            pick.connect("changed", keep)
        keep()
        return question

    def search(self, question, choice, pull=False):
        """The closest passages, as an operation of its own: the page waits disabled, but
        Read now below it stays usable from the start, and so does every other page after it.
        What a search brings when its page no longer waits is dropped. `pull` downloads the
        search models that are missing without asking, for the button that says so."""
        self.lookup += 1
        op = self.waiting = self.lookup
        self.page.set_sensitive(False)
        self.status.set_text(tr("Searching…"))
        self.bar.set_fraction(0)
        self.bar.show()
        self.pulsing = True
        GLib.timeout_add(150, self.pulse)
        self.read_action = lambda: self.read_now(question, choice)
        # Reading is there from the start, before anything is looked at. Documents of one's own
        # alone have no topics to read by their titles.
        self.read_button.set_visible(bool(choice.of(webshare.installed())))
        without = tr("You can read the topics without the search model.")

        def unavailable(missing, error="", note="", retry=None):
            self.results(question, choice, webshare.Answer([], [], failed=True), missing, note, retry)
            self.status.set_text(error[:260])

        def looked(ready, error):
            if error:
                return unavailable([], error)
            self.read_button.set_visible(ready.readable)
            # A search model on its way was asked for by name, after whatever was declined before:
            # it is waited for and not asked about again. Canceling it leaves what was declined.
            awaited = [m for m in ready.missing if m["id"] in self.coming()]
            wanted = [m for m in ready.missing if m["id"] not in self.refused and m not in awaited]
            if pull and ready.missing:
                return fetch(ready, ready.missing)
            if wanted:
                answer = self.model_choice(sum(m["file_mb"] for m in wanted), ready.readable, ready.searchable)
                if self.waiting != op:
                    return None
                if answer == DOWNLOAD:
                    return fetch(ready, wanted + awaited)
                if answer not in (READ, AVAILABLE):                 # dismissed: the page as it was, with the question
                    return self.end_wait()                          # and its lists, and the next search asks again
                self.refused.update(m["id"] for m in wanted)        # an answer that does without it, once per window
                if answer == READ:
                    return self.read_now(question, choice, without, True)
            if awaited and not wanted:                  # nothing else to ask about: this question waits for it
                return fetch(ready, awaited)
            if ready.missing and not ready.searchable:              # declined earlier, and nothing else to search
                if not ready.readable:
                    return unavailable(ready.missing)
                return self.read_now(question, choice, without, True)
            return find(ready.missing)

        def fetch(ready, models):
            """The download belongs to the window, not to this page: Read now leaves it running,
            with its line and its Cancel under whatever is read."""
            self.status.set_text("")

            def ended(error):
                if self.waiting != op:
                    return False
                if error is CANCELED:                   # the page as it was, like the question dismissed
                    self.end_wait()
                elif error:
                    unavailable(ready.missing, error, tr("The download failed. You can still read the topics.")
                                if ready.readable else "", lambda: self.search(question, choice, True))
                else:
                    find([m for m in ready.missing if runtime.find_model_file(m["file"]) is None])
                return True
            self.download_models(models, ended)

        def find(missing):
            self.status.set_text(tr("Searching…"))

            def slow():
                if self.waiting == op and self.read_button.get_visible():
                    self.status.set_text(tr("Search is still running. You can read now."))
                return False
            GLib.timeout_add_seconds(SLOW, slow)

            def work():
                with self.one_search:                   # behind a search that nobody waits for any more
                    return packsearch.search(question, choice) if self.waiting == op else None

            def done(answer, error):
                if error:
                    return unavailable(missing, error)
                return self.results(question, choice, answer, missing)
            self.lookup_work(op, work, done)
        self.lookup_work(op, lambda: packsearch.before_search(choice), looked)

    def lookup_work(self, op, work, done):
        """`work` in a thread. `done(result, error)` follows only while the page of search
        number `op` still waits for it: after Read now, another page or another search, what
        comes late changes nothing. A window closed meanwhile goes when the last one ends."""
        self.lookups += 1

        def complete(result, error):
            self.lookups -= 1
            if self.close_after:
                if not self.at_work():
                    self.destroy()
            elif self.waiting == op:
                done(result, error)
            return False

        def worker():
            try:
                result = work()
            except Exception as exc:
                details = exc.stderr if isinstance(exc, subprocess.CalledProcessError) else str(exc)
                GLib.idle_add(complete, None, details or str(exc) or type(exc).__name__)
            else:
                GLib.idle_add(complete, result, None)
        threading.Thread(target=worker, daemon=True).start()

    def end_wait(self):
        """The page is the person's again. A search still at work is left to end by itself."""
        self.waiting = None
        self.page.set_sensitive(True)
        self.pulsing = False
        self.bar.hide()
        self.read_button.hide()
        self.status.set_text("")

    def model_dialog(self, size, readable, searchable):
        """What to do about a search model that is not here, each answer by its name. Reading
        comes first and is where Enter lands; with nothing to read that is Cancel. Cancel
        decides nothing: it only takes the question away, like Escape and closing it."""
        dialog = Gtk.Dialog(title=tr("Search Knowledge Packs"), transient_for=self, modal=True)
        box = dialog.get_content_area()
        box.set_spacing(8)
        box.set_border_width(12)
        words = [tr("The search model needs a one-time download of {size} MB.").format(size=size)]
        if readable:
            words.append(tr("You can read the topics without the search model."))
        for text in words:
            box.add(Gtk.Label(xalign=0, wrap=True, max_width_chars=48, label=text))
        dialog.answers = [answer for answer, offered in ((READ, readable), (DOWNLOAD, True), (AVAILABLE, searchable),
                                                         (CANCEL, True)) if offered]
        names = {READ: (tr("Read now"), "view-list-symbolic"),
                 DOWNLOAD: (tr("Download search model"), "folder-download-symbolic"),
                 AVAILABLE: (tr("Search available packs"), "system-search-symbolic"), CANCEL: (tr("Cancel"), None)}
        for number, answer in enumerate(dialog.answers):            # below each other: side by side they are too wide
            label, symbol = names[answer]
            widget = button(label, lambda n=number: dialog.response(n), symbol, main=answer == READ)
            widget.set_halign(Gtk.Align.FILL)
            box.add(widget)
            if answer == (READ if readable else CANCEL):
                dialog.safe = widget
        return dialog

    def model_choice(self, size, readable, searchable):
        """The answer chosen. Escape and closing the dialog are Cancel."""
        dialog = self.model_dialog(size, readable, searchable)
        dialog.show_all()
        dialog.safe.grab_focus()
        number = dialog.run()
        dialog.destroy()
        return dialog.answers[number] if 0 <= number < len(dialog.answers) else CANCEL

    def read_now(self, question, choice, note="", download=False):
        """From a question to the topics by their titles, with the same text and the same
        language and category. It starts nothing: no search model and no download."""
        self.end_wait()
        if not question.strip():
            self.home()
            return
        self.find_titles(question, choice, note, download)

    def find_titles(self, query, choice, note="", download=False, focus=None, then=None):
        """Titles and the authors' search terms, with no search model. `then` follows the list."""
        def found(result):
            self.titles_found(query, choice, result, focus, note, download)
            if then:
                then()
        self.job(tr("Find in titles"), lambda: packsearch.find_titles(query, choice), found)

    def titles_found(self, query, choice, found, focus=None, note="", download=False):
        """`note` says why the titles stand where passages were asked for, and `download`
        offers the search model that was declined."""
        def home():
            if found.matches:
                return self.home()
            self.language = choice.language     # nothing found: the Knowledge Packs of the same language, with the text
            return self.home(asked=query)
        self.clear(tr("Find in titles"))
        back = button(tr("Back"), home, BACK)
        self.row(back)
        packs = packsearch.Sources().packs()
        if packs:
            self.search_box(packs, query, choice)
        self.heading(tr("Find in titles"), "large")
        if note:
            self.line(note)
        if download:
            self.row(button(tr("Download search model"), lambda: self.search(query, choice, True),
                            "folder-download-symbolic"))
        self.line(tr("Also searches terms supplied by the author."))
        def shown(key=None, then=None):
            """The list again. Never the rows of a Knowledge Pack that has changed since they
            were read: then the titles are looked up again in what is installed now."""
            if any(source.changed() for source in found.sources.values()):
                return self.find_titles(query, choice, note, download, key, then)
            self.titles_found(query, choice, found, key, note, download)
            if then:
                then()
        selected = self.matches(found, lambda then: shown(focus, then), True, shown, focus)
        self.page.show_all()
        (selected or back).grab_focus()

    def matches(self, found, again, named, back, focus=None):
        """The topics found, each a button that opens it and nothing else: no excerpt, and
        nothing opens by itself, with its Knowledge Pack and language beside it. `named` is a
        list from several Knowledge Packs, where two of the same title are told apart.
        `again(then)` shows the list once more after a topic could not be read, and `then`
        follows it. Returns the button of `focus`, which is (Knowledge Pack, document)."""
        if found.unread:
            self.line(tr("Not searched this time: {names}").format(names=", ".join(found.unread)))
        if not found.matches:
            self.line(tr("No matching titles or search terms."))
        shown = [(m.row.title, m.row.pack) for m in found.matches]
        selected = None
        for match in found.matches:
            row, source = match.row, found.sources[match.row.key]
            about = [row.pack]
            if source.speaks:
                about.append(", ".join(webshare.language_name(code) for code in sorted(source.speaks)))
            if named and shown.count((row.title, row.pack)) > 1:        # two topics that read the same
                about.append(source.collection)
            if [(m.row.title, m.row.key) for m in found.matches].count((row.title, row.key)) > 1:
                about.append(row.document)
            if match.term:
                about.append(tr("Search term: {term}").format(term=match.term))

            def read(source=source, row=row):
                def loaded(hit):
                    if hit is None:
                        again(lambda: self.read_error(source.collection, source.title, source.stamp))
                    else:
                        self.topic(hit, lambda: back((row.key, row.document)))
                self.job(tr("Find in titles"), lambda: packsearch.topic(source, row.document), loaded)
            item = button("\n".join([row.title, "  ·  ".join(about)]), read)
            item.set_halign(Gtk.Align.FILL)
            label = item.get_child()
            label.set_xalign(0)
            label.set_line_wrap(True)
            label.set_line_wrap_mode(Pango.WrapMode.WORD_CHAR)
            self.add_to_page(item)
            if (row.key, row.document) == focus:
                selected = item
        return selected

    def text(self, words, small=False):
        """A paragraph to read, which can be marked and copied."""
        label = Gtk.Label(xalign=0, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR, selectable=True,
                          max_width_chars=70)
        words = GLib.markup_escape_text(words)
        label.set_markup(f"<small>{words}</small>" if small else words)
        label.set_can_focus(False)                  # or the page opens with all of it marked
        return self.add_to_page(label)

    def results(self, question, choice, answer, missing=(), note="", retry=None):
        """`missing` are the search models that were not here, `note` stands in for the line
        of a search that failed, and `retry` is what Try again does then."""
        def again():
            self.results(question, choice, answer, missing, note, retry)
        self.clear(tr("Closest passages"))
        self.row(button(tr("Back"), self.home, BACK))
        packs = packsearch.Sources().packs()
        if packs:
            self.search_box(packs, question, choice)
        self.heading(tr("Closest passages"), "large")
        if answer.failed:
            self.line(note or tr("Search is unavailable right now."))   # busy or broken: the engine does not say which
        elif not answer.hits and not choice.of(packs):
            self.line(tr("No Knowledge Pack here is in that language and category. "
                         "Choose others and search again."))
        elif not answer.hits:
            self.line(tr("No passages were returned."))
        else:
            self.line(tr("These are the passages closest to your question. A passage may not answer it."))
        if answer.omitted:
            self.line(tr("Not searched this time: {names}").format(names=", ".join(answer.omitted)))
        if answer.failed or answer.omitted:
            ways = []
            if choice.of(webshare.installed()):
                ways.append(button(tr("Read now"), lambda: self.read_now(question, choice, "", bool(missing)),
                                   "view-list-symbolic", main=answer.failed))
            if retry or not missing:            # a missing search model is not there the next time either
                ways.append(button(tr("Try again"), retry or (lambda: self.search(question, choice)),
                                   "view-refresh-symbolic"))
            if missing and not retry:
                ways.append(button(tr("Download search model"), lambda: self.search(question, choice, True),
                                   "folder-download-symbolic"))
            for way in ways:                    # below each other, like the buttons of a collection
                self.add_to_page(way)
        for hit in answer.hits:
            source, paragraphs = hit["pack"], hit["paragraphs"]
            self.heading(hit["title"])
            whole = button(tr("Read the complete topic"), lambda h=hit: self.topic(h, again),
                           "document-open-symbolic")
            if hit["partway"] and paragraphs:       # the steps before it may be the ones that matter most
                self.line(tr("This passage starts partway through the topic."))
                self.add_to_page(whole)
                paragraphs = ["… " + paragraphs[0], *paragraphs[1:]]
            elif paragraphs[:1] == [hit["title"]]:
                paragraphs = paragraphs[1:]
            for words in paragraphs:
                self.text(words)
            self.text(f"{source.title}: {hit['cited']}", small=True)
            if hit["url"]:
                self.text(tr("Source: {url}").format(url=hit["url"]), small=True)
            if not hit["partway"]:
                self.add_to_page(whole)
        published = {hit["pack"].name: hit["pack"] for hit in answer.hits if hit["pack"].manifest}
        for source in published.values():
            for words in webshare.terms_lines(source):
                self.text(words, small=True)
        self.page.show_all()

    def topic(self, hit, back):
        """The complete topic as the search read it, so its text and its source are always of the
        same Knowledge Pack, whatever was installed or removed since."""
        source, title = hit["pack"], hit["title"]
        place = self.pane.get_vadjustment().get_value()

        def go_back():
            back()
            if not self.returning:       # a changed pack may have returned to the installed list
                self.back_to(place)
        self.clear(title)
        first = button(tr("Back"), go_back, BACK)
        self.row(first)
        self.heading(title, "x-large")
        for words in hit["topic"]:
            self.heading(words) if source.manifest and doc.is_heading(words) else self.text(words)
        if hit["url"]:
            self.text(tr("Source: {url}").format(url=hit["url"]), small=True)
        for words in webshare.terms_lines(source) if source.manifest else [source.title]:
            self.text(words, small=True)
        self.row(button(tr("Back"), go_back, BACK))
        self.page.show_all()
        first.grab_focus()

    def installed(self, packs):
        """Under their categories, as on the shared pages, all of them or the ones in one language."""
        languages = webshare.languages_of(packs)
        if self.language not in languages or len(languages) < 2:
            self.language = ""                              # never a filter without the buttons to undo it
        names = [("", tr("All languages")), *((code, webshare.language_name(code)) for code in languages)]
        if len(languages) > LANGUAGE_BUTTONS:
            pick = Gtk.ComboBoxText()
            for code, name in names:
                pick.append(code or "all", name)
            pick.set_active_id(self.language or "all")
            pick.connect("changed", lambda box: show("" if box.get_active_id() == "all" else box.get_active_id()))
            pick.set_halign(Gtk.Align.START)
            pick.get_accessible().set_name(tr("Language"))
            self.add_to_page(pick)
        elif len(languages) > 1:
            choose = self.add_to_page(Gtk.ButtonBox(layout_style=Gtk.ButtonBoxStyle.EXPAND, homogeneous=False))
            choose.set_halign(Gtk.Align.START)
            choose.get_accessible().set_name(tr("Language"))
            first = None
            for code, name in names:
                option = Gtk.RadioButton.new_with_label_from_widget(first, name)
                first = first or option
                option.set_mode(False)                      # drawn as a button, the chosen one pressed
                option.set_active(code == self.language)
                option.connect("toggled", lambda o, c=code: o.get_active() and show(c))
                choose.add(option)
        page, shown = self.page, self.add_to_page(Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8))

        def show(language, chosen=True):
            self.language = language
            if chosen and self.language_pick:           # only a language chosen here goes to the question
                self.language_pick.set_active_id(language or "all")
            for child in shown.get_children():
                child.destroy()
            self.open_buttons.clear()
            listed = webshare.Choice(language).of(packs)
            self.page = shown
            try:
                for code in webshare.categories_of(listed):
                    self.heading(webshare.category_name(code, i18n._lang()))
                    self.listing([self.installed_row(p, len(languages) > 1 and p.speaks != {language})
                                  for p in webshare.Choice(category=code).of(listed)])
            finally:
                self.page = page
            shown.show_all()
        show(self.language, False)

    def installed_row(self, entry, told):
        details = tr("{id}, version {version}, {documents} documents").format(
            id=entry.name, version=entry.manifest.get("version", "?"),
            documents=(entry.manifest.get("index") or {}).get("documents", "?"))
        if told and entry.speaks:
            details = ", ".join(webshare.language_name(x) for x in sorted(entry.speaks)) + "  ·  " + details
        stamp = webshare.stamp(entry.name)
        actions = Gtk.Box(spacing=6)
        opener = button(tr("Open"), lambda: self.open_pack(entry, stamp), "document-open-symbolic")
        opener.get_accessible().set_name(tr("Open {title}").format(title=entry.title))
        self.open_buttons[entry.name] = opener
        actions.add(opener)
        if doc.is_system(entry.name):
            details += "\n" + tr("Comes with AI-2")
        else:
            actions.add(button(tr("Remove"), lambda: self.remove(entry.name, entry.manifest),
                               "user-trash-symbolic"))
        return entry.title, details, actions

    def open_pack(self, entry, stamp):
        place = self.pane.get_vadjustment().get_value()

        def home():
            self.home(entry.name)
            self.back_to(place)

        def loaded(source):
            if source is None or source.changed():
                home()
                self.read_error(entry.name, entry.title, stamp)
                return
            self.contents(source, home)
        self.job(tr("Contents"), lambda: packsearch.contents(entry, stamp), loaded)

    def read_error(self, name, title, stamp):
        changed = stamp and webshare.stamp(name) != stamp
        self.status.set_text(tr("This pack has changed. Open it again.") if changed else
                             tr("Could not read {title}.").format(title=title))

    def contents(self, source, home, focus=None, query="", found=None):
        """Keep the original list while reading. Never reopen a changed edition from it.
        With `found`, the topics that Find in titles found for `query` in this Knowledge Pack
        stand in place of the list."""
        if source.changed():
            home()
            self.read_error(source.name, source.title, source.stamp)
            return
        self.clear(tr("Contents"))
        back = button(tr("Back"), home, BACK)
        self.add_to_page(back)
        self.heading(source.title, "x-large")
        if source.speaks:
            self.line(", ".join(webshare.language_name(code) for code in sorted(source.speaks)))
        self.heading(tr("Contents"), "large")
        wanted = Gtk.Entry(text=query, max_length=webshare.MAX_QUESTION)
        wanted.set_placeholder_text(tr("Find in titles"))
        wanted.get_accessible().set_name(tr("Find in titles"))
        wanted.set_tooltip_text(tr("Also searches terms supplied by the author."))

        def find():
            text = wanted.get_text().strip()
            if not text:                                # an emptied box is the whole list again
                self.contents(source, home)
                return
            self.job(tr("Find in titles"), lambda: packsearch.find_in(text, [source]),
                     lambda result: self.contents(source, home, None, text, result))
        wanted.connect("activate", lambda *_: find())
        line = self.row(wanted, button(tr("Find in titles"), find, "edit-find-symbolic"))
        line.set_child_packing(wanted, True, True, 0, Gtk.PackType.START)
        if found is not None:
            selected = self.matches(found, lambda then: (self.contents(source, home, None, query, found), then()), False,
                                    lambda key: self.contents(source, home, key, query, found), focus)
            self.row(button(tr("Show all topics"), lambda: self.contents(source, home), "view-list-symbolic"),
                     button(tr("Ask a question"), lambda: self.home(asked=query), "system-search-symbolic"))
            self.page.show_all()
            (selected or wanted).grab_focus()
            return

        def read(document):
            def loaded(hit):
                if source.changed():
                    home()
                    self.read_error(source.name, source.title, source.stamp)
                elif hit is None:
                    self.read_error(source.name, source.title, source.stamp)
                else:
                    self.topic(hit, lambda: self.contents(source, home, document))
            self.job(tr("Contents"), lambda: packsearch.topic(source, document), loaded)

        selected = back
        if not source.titles:
            self.line(tr("This pack has no topics."))
        for document, title in sorted(source.titles.items(), key=webshare.topic_order):
            item = button(title, lambda d=document: read(d))
            item.set_halign(Gtk.Align.FILL)
            label = item.get_child()
            label.set_xalign(0)
            label.set_line_wrap(True)
            label.set_line_wrap_mode(Pango.WrapMode.WORD_CHAR)
            self.add_to_page(item)
            if document == focus:
                selected = item
        self.page.show_all()
        selected.grab_focus()

    def remove(self, name, manifest):
        title = str(manifest.get("title") or name)
        prompt = tr("Remove “{title}” from this computer?").format(title=title)
        if self.message(prompt, confirm=True):
            self.job(tr("Removing…"), lambda: packcreator.run_cli(["knowledge", "remove", "--", name]),
                     lambda _: (self.home(), self.status.set_text(tr("Knowledge Pack removed."))))

    def browse(self):
        cmd = about.terminal_window(tr("Knowledge Packs"), "100x38", ["ai-2", "knowledge", "browse"])
        if not about.open_window(cmd):
            self.message(tr("A terminal is needed to open the community catalog."))

    def share_choice(self):
        self.clear(tr("Share Knowledge Packs"), shown=True)
        self.line(tr("Phones, tablets and other computers nearby can read and search your Knowledge Packs in their "
                     "browser. They need no internet and nothing to install."))
        if self.language:
            self.line(tr("Knowledge Packs in every language are shared, not only the ones in {language} that the "
                         "list shows now.").format(language=webshare.language_name(self.language)))
        self.choices([
            ("network-workgroup-symbolic", tr("On the network you are using"),
             tr("For devices on the same Wi-Fi or cable network as this computer."), self.share),
            ("network-wireless-symbolic", tr("With a Wi-Fi network of its own"),
             tr("For places without Wi-Fi. This computer makes a network that the other devices join."), self.own_wifi)])
        self.add_to_page(button(tr("Back"), self.home, BACK))
        self.page.show_all()

    def share(self):
        """Lets the browsers on the local network read the Knowledge Packs, as
        `ai-2 share` does, until Stop sharing or until this window closes."""
        found = webshare.addresses()
        if not found:
            self.message(tr("This computer has no address on a local network. Connect it to the Wi-Fi or by cable, "
                            "then try again. Where there is no network, choose With a Wi-Fi network of its own."))
        elif len(found) == 1:
            self.start_sharing(found[0][1])
        else:
            self.choose_network(found)

    def choose_network(self, found):
        self.clear(tr("Share Knowledge Packs"), shown=True)
        self.line(tr("This computer has more than one network address. Choose the one to share on."))
        self.listing([(tr("Wi-Fi") if webshare.is_wireless(card) else tr("Cable"), f"{address} ({card})",
                       button(tr("Share here"), lambda a=address: self.start_sharing(a)))
                      for card, address in found])
        self.add_to_page(button(tr("Back"), self.share_choice, BACK))
        self.page.show_all()

    def own_wifi(self, note=""):
        """For where there is no network: this computer makes one."""
        def look():
            bus = ownwifi.Bus()
            return bus, ownwifi.find_card(bus)
        self.job(tr("Looking at the Wi-Fi of this computer…"), look, lambda found: self.offer_wifi(*found, note))

    def offer_wifi(self, bus, card, note=""):
        self.clear(tr("With a Wi-Fi network of its own"), shown=True)
        if card.network:
            self.warning(tr("This computer leaves the Wi-Fi network “{name}” while it shares, and goes back to it "
                            "afterwards.").format(name=card.network))
        self.line(tr("This computer makes a Wi-Fi network with a password, with no router and no internet. The devices "
                     "that join it can read the Knowledge Packs and reach nothing else."))
        self.row(button(tr("Start the network"), lambda: self.start_sharing(wifi=ownwifi.OwnWifi(bus, card)),
                        "network-wireless-symbolic", main=True),
                 button(tr("Back"), self.share_choice, BACK))
        self.page.show_all()
        self.status.set_text(note)

    def warning(self, text):
        bar = Gtk.InfoBar(message_type=Gtk.MessageType.WARNING)
        content = bar.get_content_area()
        image = icon("dialog-warning-symbolic", Gtk.IconSize.LARGE_TOOLBAR)
        if image:
            content.pack_start(image, False, False, 0)
        label = Gtk.Label(xalign=0, wrap=True, max_width_chars=60)
        label.set_markup("<b>" + GLib.markup_escape_text(text) + "</b>")
        content.pack_start(label, True, True, 0)
        self.add_to_page(bar)

    def start_sharing(self, host=None, wifi=None):
        """On the address `host`, or on the network that `wifi` makes."""
        def work():
            try:
                return prepare()
            except Exception as exc:
                if not wifi:
                    raise
                return None, None, None, wifi, f"{exc}\n{self.end_wifi(wifi)}".strip(), isinstance(exc, ownwifi.Changed)

        def prepare():
            """Everything except answering: that begins in shared(), when the
            page with its Stop button is there."""
            from .cli import share_server
            library = webshare.Library()
            if not library.packs():
                return library, None, None, None
            if wifi:
                wifi.start()
            address = wifi.host if wifi else host
            code = webshare.qr_png(webshare.page_address(address, webshare.PORT), 5 if wifi else 6)
            try:
                server = share_server(address, webshare.PORT, library)
            except OSError as exc:
                if exc.errno != errno.EADDRINUSE:
                    raise
                raise RuntimeError(tr("The Knowledge Packs are already shared from this computer, or another "
                                      "program uses port {port}.").format(port=webshare.PORT)) from exc
            return library, webshare.Sharing(server), code, wifi

        def closed(result):
            self.starting = None
            if result[1]:
                result[1].stop()
            if wifi and wifi.on:
                self.wifi = wifi
                self.closing()
                return True
        self.starting = wifi
        self.job(tr("Starting to share…"), work, lambda result: self.shared(*result), closed=closed)

    def end_wifi(self, wifi):
        """In a worker thread, as it can take seconds. What the person should know, if anything."""
        try:
            name = wifi.card.network
            if wifi.stop(lambda: self.progress(tr("Going back to the Wi-Fi network “{name}”…").format(name=name))):
                return ""
        except ownwifi.Trouble as exc:
            return str(exc)
        return tr("This computer could not go back to the Wi-Fi network “{name}”. Choose it in the network menu "
                  "of the panel.").format(name=wifi.card.network)

    def shared(self, library, sharing, code, wifi=None, trouble="", changed=False):
        self.starting = None
        if trouble:
            if wifi.on:
                self.wifi = wifi
                self.wifi_still_on(trouble)
            elif changed:
                self.own_wifi(trouble)
            else:
                self.message(trouble)
            return
        self.clear(tr("Share Knowledge Packs"))
        if sharing is None:
            self.add_to_page(Gtk.Label(xalign=0, wrap=True, label=tr("There is no Knowledge Pack to share.")))
            self.held_back(library)
            self.add_to_page(button(tr("Back"), self.home, BACK))
            self.page.show_all()
            return
        self.sharing, self.wifi = sharing, wifi
        try:
            self.sharing_page(sharing, code, wifi)
            sharing.start()
        except Exception as exc:
            self.stop_sharing()
            self.message(str(exc))

    def large(self, box, text, size="xx-large"):
        label = Gtk.Label(xalign=0, selectable=True, wrap=True)
        label.set_markup(f"<span size='{size}' weight='bold'>" + GLib.markup_escape_text(text) + "</span>")
        box.pack_start(label, False, False, 0)

    def code_picture(self, box, png, name):
        image = picture(png) if png else None
        if image:
            image.set_halign(Gtk.Align.START)
            image.get_accessible().set_name(name)
            box.pack_start(image, False, False, 0)

    def wifi_steps(self, sharing, code, wifi):
        """Two steps for the reader, side by side: join the network, open the address."""
        both = self.add_to_page(Gtk.Box(spacing=16, homogeneous=True))
        join, read = (Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6) for _ in range(2))
        for box in (join, read):
            both.pack_start(box, True, True, 0)
        join.pack_start(Gtk.Label(xalign=0, wrap=True, label=tr("1. On the phone, tablet or computer, join this Wi-Fi "
                                                              "network:")), False, False, 0)
        self.large(join, wifi.name, "large")
        join.pack_start(Gtk.Label(xalign=0, label=tr("Password:")), False, False, 0)
        self.large(join, wifi.password, "x-large")
        self.code_picture(join, webshare.qr_png(wifi.code, 5), tr("QR code that joins the Wi-Fi network"))
        read.pack_start(Gtk.Label(xalign=0, wrap=True, label=tr("2. Then open this address in its browser:")),
                        False, False, 0)
        self.large(read, sharing.url, "large")
        self.code_picture(read, code, tr("QR code of the address"))
        self.add_to_page(Gtk.Label(xalign=0, wrap=True, max_width_chars=70, label=tr(
            "The device may say that this network has no internet. That is right, stay connected to it.")))
        self.add_to_page(Gtk.Label(xalign=0, wrap=True, max_width_chars=70, label=tr(
            "Everyone who joins with this password can read the Knowledge Packs below. Your own documents and your "
            "chats are not shared. The network ends when you close this window.")))

    def sharing_page(self, sharing, code, wifi=None):
        if wifi:
            self.wifi_steps(sharing, code, wifi)
        else:
            self.add_to_page(Gtk.Label(xalign=0, wrap=True, label=tr(
                "Open this address in the browser of a phone, tablet or computer on the same network:")))
            self.large(self.page, sharing.url)
            self.code_picture(self.page, code, tr("QR code of the address"))
            self.add_to_page(Gtk.Label(xalign=0, wrap=True, max_width_chars=70, label=tr(
                "Everyone who can reach this address can read the Knowledge Packs below, without a password. "
                "Your own documents and your chats are not shared. Sharing ends when you close this window.")))
        self.heading(tr("Shared Knowledge Packs"))
        titles = self.add_to_page(Gtk.Label(xalign=0, wrap=True))
        gone_heading = self.heading(tr("No longer shared"))
        gone = self.add_to_page(Gtk.Label(xalign=0, wrap=True, max_width_chars=70))
        self.held_back(sharing.library)
        self.page.show_all()
        gone_heading.hide()
        gone.hide()
        missed = 0

        def look():
            """Every few seconds: what is shared now, and whether the address still is this computer's."""
            nonlocal missed
            if self.sharing is not sharing:
                return False
            titles.set_text("\n".join(p.title for p in sharing.library.packs()))
            if sharing.library.stopped:
                gone.set_text(tr("Changed or removed since you started. To share them as they are now, stop sharing "
                                 "and start it again.") + "\n" + "\n".join(sharing.library.stopped))
                gone_heading.show()
                gone.show()
                self.status.set_text(tr("Some Knowledge Packs are no longer shared. The list above names them."))
            # Twice in a row, so that a moment without the network does not end it; not knowing is not a no.
            lost = ""
            if webshare.has_address(sharing.host) is False:
                lost = tr("Sharing has ended, because this computer no longer has the address "
                          "{address}. You can start it again.").format(address=sharing.host)
            elif wifi and not wifi.guarded():
                lost = tr("Sharing has ended, because this computer could no longer keep the Wi-Fi network apart "
                          "from its other networks. You can start it again.")
            missed = missed + 1 if lost else 0
            if missed >= 2:
                self.stop_sharing(lost)
                return False
            return True
        look()
        GLib.timeout_add_seconds(LOOK_EVERY, look)
        self.stop_button.show()
        self.stop_button.grab_focus()

    def held_back(self, library):
        """The Knowledge Packs that are left out, and why."""
        if library.held:
            self.heading(tr("Not shared"))
        for name in library.held:
            title = str((pack.manifest_of(name) or {}).get("title") or name)
            why = (tr("{title}: it also holds documents of your own. The command ai-2 share, typed in a terminal, "
                      "says how to change that.") if pack.local_documents(name) else tr("{title}: it cannot be read."))
            self.add_to_page(Gtk.Label(xalign=0, wrap=True, max_width_chars=70, label=why.format(title=title)))

    def end_sharing(self):
        """The pages, at once. A Wi-Fi network of its own takes longer: stop_sharing() and closing()."""
        sharing, self.sharing = self.sharing, None
        if sharing:
            sharing.stop()
        self.stop_button.hide()

    def stop_sharing(self, status=None):
        status = status or tr("Nothing is shared now.")
        self.end_sharing()
        wifi = self.wifi
        if not wifi:
            self.home()
            self.status.set_text(status)
            return

        def ended(trouble):
            if wifi.on:
                self.wifi_still_on(trouble)
                return
            self.wifi = None
            self.home()
            self.status.set_text(f"{status}\n{trouble}".strip())
        self.job(tr("Ending the Wi-Fi network…"), lambda: self.end_wifi(wifi), ended)

    def wifi_still_on(self, trouble):
        """The pages are closed, but the network may not be. Stop sharing stays to try again."""
        self.clear(tr("Share Knowledge Packs"))
        self.add_to_page(Gtk.Label(xalign=0, wrap=True, max_width_chars=70, label=trouble))
        self.page.show_all()
        self.status.set_text(tr("The Knowledge Packs are no longer shared."))
        self.stop_button.show()
        self.stop_button.grab_focus()

    def install(self):
        files = self.choose(tr("Choose a Knowledge Pack"), Gtk.FileChooserAction.OPEN, ["*.ai2pack"])
        if not files:
            return
        try:
            manifest = pack.read_manifest(files[0])
            model = next(m for m in pack.embedding_models() if m["id"] == manifest["embedder"]["id"])
        except (pack.PackError, OSError, ValueError) as exc:
            self.message(str(exc))
            return
        prompt = tr("Install “{title}” on this computer?").format(title=manifest["title"])
        if pack.manifest_of(manifest["id"]):
            prompt += "\n" + tr("This will replace the installed copy.")
        if self.confirm_model(model, prompt, always=True):
            self.job(tr("Installing…"), lambda: packcreator.run_cli(["knowledge", "install", "--", files[0]],
                     report=self.progress), lambda _: (self.home(), self.status.set_text(tr("Knowledge Pack installed."))))

    def confirm_model(self, model, prompt, always=False):
        if model["id"] in self.coming():
            # Installing or creating would download the same search model a second time.
            self.message(tr("The search model that this needs is being downloaded. "
                            "Try again when the download has ended."))
            return False
        if runtime.find_model_file(model["file"]) is None:
            prompt += "\n" + tr("The search model needs a one-time download of {size} MB.").format(size=model["file_mb"])
            return self.message(prompt, confirm=True)
        return not always or self.message(prompt, confirm=True)

    def editor(self):
        self.clear(tr("Create a Knowledge Pack"))
        title = self.field(tr("Knowledge Pack title"), Gtk.Entry())
        languages = Gtk.ComboBoxText.new_with_entry()
        for code, label in {"en": "English", "es": "Español", "de": "Deutsch", "pl": "Polski"}.items():
            languages.append(code, label)
        if not languages.set_active_id(i18n._lang()):
            languages.set_active_id("en")
        self.field(tr("Document language (or enter a language code)"), languages)
        # The headings of the author's own search terms paragraphs, in the author's words:
        # AI-2 has no list of them. They never follow the language of the window.
        labels = Gtk.TextView(wrap_mode=Gtk.WrapMode.WORD_CHAR, accepts_tab=False)
        self.add_to_page(Gtk.Label(label=tr("Search term labels (optional)"), xalign=0))
        labels.get_accessible().set_name(tr("Search term labels (optional)"))
        self.add_to_page(scroll(labels, 44))
        hint = self.line(tr("Copy each heading exactly as it appears in your topics, without the colon. "
                            "Use one line per heading."))
        labels.get_accessible().set_description(hint.get_text())
        wrong = self.line("")
        wrong.set_no_show_all(True)
        paths = Gtk.ListStore(str, str)
        files = Gtk.TreeView(model=paths, headers_visible=False)
        files.append_column(Gtk.TreeViewColumn(tr("Documents"), Gtk.CellRendererText(), text=1))
        files.get_accessible().set_name(tr("Documents"))
        self.add_to_page(scroll(files, 55))

        def add_paths(items):
            existing = {row[0] for row in paths}
            for path in items:
                if path and path not in existing:
                    paths.append([path, Path(path).name])
                    existing.add(path)

        def dropped(_widget, context, _x, _y, data, _info, time):
            local = [Gio.File.new_for_uri(uri).get_path() for uri in data.get_uris()]
            add_paths(local)
            Gtk.drag_finish(context, any(local), False, time)

        files.drag_dest_set(Gtk.DestDefaults.ALL, [Gtk.TargetEntry.new("text/uri-list", 0, 0)], Gdk.DragAction.COPY)
        files.connect("drag-data-received", dropped)
        row = self.add_to_page(Gtk.Box(spacing=6))
        row.add(button(tr("Add documents…"), lambda: add_paths(self.choose(
            tr("PDF and text documents"), Gtk.FileChooserAction.OPEN, multiple=True)), "list-add-symbolic"))

        def remove():
            model, selected = files.get_selection().get_selected()
            if selected:
                model.remove(selected)
        row.add(button(tr("Remove selected"), remove, "list-remove-symbolic"))
        notes = Gtk.TextView(wrap_mode=Gtk.WrapMode.WORD_CHAR)
        notes.get_accessible().set_name(tr("Paste notes (optional)"))
        self.add_to_page(Gtk.Label(label=tr("Paste notes (optional)"), xalign=0))
        self.add_to_page(scroll(notes, 64))

        def build():
            buf = labels.get_buffer()
            headings = [line.strip() for line in buf.get_text(*buf.get_bounds(), True).splitlines() if line.strip()]
            if headings and packcontents.labels_problem(headings):
                wrong.set_text(tr("Enter each heading only once and leave out the colon."))
                wrong.show()
                labels.grab_focus()                 # what was typed stays, and nothing has started
                return
            wrong.hide()
            language = languages.get_active_id() or languages.get_child().get_text().strip()
            buf = notes.get_buffer()
            text = buf.get_text(*buf.get_bounds(), True)
            chosen = [row[0] for row in paths]
            name = title.get_text().strip()
            if not name or not (chosen or text.strip()):
                self.message(tr("Enter a title and add a document or some notes."))
                return
            if not packcreator.valid_language(language):
                self.message(tr("Choose a language for the documents."))
                return
            model = packcreator.model_for(language)
            if model["ram_peak_mb"] + RAM_HEADROOM_MIB > detect().ram_mib:
                self.message(tr("This computer has too little memory to build a Knowledge Pack in this language. "
                                "Create it on a computer with more memory and copy the Knowledge Pack file here."))
                return
            if self.confirm_model(model, tr("Create this private collection?")):
                self.job(tr("Creating your private collection…"), lambda: packcreator.create(
                    name, language, chosen, text, self.download_progress, self.started,
                    progress=self.index_progress, labels=headings), lambda result: self.ready(*result),
                    cancellable=True, bar=True)
        self.row(button(tr("Create"), build, "document-new-symbolic", main=True),
                 button(tr("Back"), self.home, BACK))
        self.page.show_all()
        title.grab_focus()

    def ready(self, name, details):
        self.clear(details["title"])
        question = self.field(tr("Try a question about this collection"), Gtk.Entry())
        answers = Gtk.TextView(editable=False, cursor_visible=False, wrap_mode=Gtk.WrapMode.WORD_CHAR)
        answers.get_accessible().set_name(tr("Closest passages"))
        def search():
            query = question.get_text().strip()
            if query:
                self.job(tr("Searching…"), lambda: packcreator.try_question(name, query),
                         answers.get_buffer().set_text)
        question.connect("activate", lambda *_: search())
        self.add_to_page(button(tr("Search"), search, "system-search-symbolic", main=True))
        self.add_to_page(scroll(answers, 100), expand=True)

        def save():
            chosen = self.choose(tr("Save a Knowledge Pack file"), Gtk.FileChooserAction.SAVE, name=name + pack.SUFFIX)
            if not chosen:
                return
            path = Path(chosen[0])
            if not path.name.endswith(pack.SUFFIX):
                path = path.with_name(path.name + pack.SUFFIX)
                if path.exists() and not self.message(tr("Replace {path}?").format(path=path), confirm=True):
                    return
            self.job(tr("Saving…"), lambda: packcreator.save_pack(name, details, path),
                     lambda _: self.status.set_text(tr("Saved to {path}").format(path=path)))
        # Below each other: side by side they are wider than the window in Spanish.
        self.add_to_page(button(tr("Save a Knowledge Pack file"), save, "document-save-symbolic"))
        self.add_to_page(button(tr("Prepare for community sharing"), lambda: self.community(name, details),
                                "document-send-symbolic"))
        self.add_to_page(button(tr("Back"), self.home, BACK))
        self.page.show_all()
        question.grab_focus()

    def community(self, name, details):
        self.clear(tr("Prepare for community sharing"))
        contact = self.field(tr("Author or contact"), Gtk.Entry())
        credit = self.field(tr("Source and attribution"), Gtk.Entry())
        license_field = Gtk.ComboBoxText()
        for license_id in packcreator.LICENSES:
            license_field.append(license_id, license_id)
        self.field(tr("License for sharing these documents"), license_field)
        category = Gtk.ComboBoxText()
        for code, label in pack.load_categories()["categories"].items():
            category.append(code, f"{code}  {label}")
        self.field(tr("Catalog category"), category)
        children = self.add_to_page(Gtk.CheckButton(label=tr("Written for children")))
        age_box = self.add_to_page(Gtk.Box(orientation=Gtk.Orientation.VERTICAL))
        age_box.set_no_show_all(True)
        ages = {}
        for code, label in pack.load_categories()["ages"].items():
            ages[code] = Gtk.CheckButton(label=label)
            age_box.add(ages[code])
            ages[code].show()
        children.connect("toggled", lambda box: age_box.set_visible(box.get_active()))
        self.add_to_page(Gtk.LinkButton.new_with_label(pack.CATALOG_URL + "/blob/main/CONTRIBUTING.md",
                                               tr("Community submission guide")))

        def prepare():
            values = (contact.get_text(), license_field.get_active_id(), credit.get_text(), category.get_active_id())
            if not all(value and value.strip() for value in values):
                self.message(tr("Enter the author, source credits, license and category."))
                return
            selected_ages = [code for code, box in ages.items() if box.get_active()] if children.get_active() else []
            if children.get_active() and not selected_ages:
                self.message(tr("Choose at least one age range."))
                return
            chosen = self.choose(tr("Choose where to save the submission"), Gtk.FileChooserAction.SELECT_FOLDER)
            if chosen:
                self.job(tr("Checking the submission…"),
                         lambda: packcreator.prepare_community(name, details, chosen[0], *values, ages=selected_ages),
                         lambda folder: self.status.set_text(tr("Files ready in {path}. Use the guide to submit them.")
                                                            .format(path=folder)))
        self.row(button(tr("Prepare submission files"), prepare, "document-save-symbolic", main=True),
                 button(tr("Back"), lambda: self.ready(name, details), BACK))
        self.page.show_all()


def open_window(create=False):
    if not Gtk.init_check()[0]:
        return False
    window = PackWindow(create=create)
    window.present()
    Gtk.main()
    return True
