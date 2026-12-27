"""Main window, the Roblox MultiHub layout (DESIGN.md): live numbers at the top, the account list always on the
left, the tools as tabs on the right (Launch first), the log across the bottom."""

import os
import threading
import time
from typing import Optional

import shiboken6
from PySide6.QtCore import QSize, Qt, QTimer
from PySide6.QtGui import QAction, QGuiApplication, QKeySequence, QTextCursor
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QButtonGroup, QComboBox, QHBoxLayout, QHeaderView,
                               QLabel, QLineEdit, QMainWindow, QMenu, QPlainTextEdit, QPushButton, QScrollArea, QSplitter,
                               QStackedWidget, QSystemTrayIcon, QTabWidget, QToolButton, QVBoxLayout, QWidget)

from .. import APP_NAME, AUTHOR, __version__, log, paths, sessions, sober, store, theme, usage
from .. import wm
from ..launcher import Launcher
from . import find_settings
from .accounts_model import ACCOUNT_ROLE, AccountFilter, AccountModel
from .common import app_icon, btn, choose, refresh_icons, row, ui
from .launch_pages import LaunchPage
from .macros_page import MacrosPage
from .my_sober_page import MySoberPage
from .presets_page import PresetsPage
from .settings_pages import AutomationSettings, HelpPage, PerfPage, SettingsPage, scrolled
from .windows_page import WindowsPage
from .accounts import AccountsMixin
from .launching import LaunchMixin
from .live import LiveMixin
from .widgets import AccountCards, AccountTable, StatBlock, eyebrow


def _split(saved: list, default: list) -> list:
    """Saved sizes of the two sides of a divider. A side hidden by an older Cellar (0) comes back: use the default."""
    return saved[:2] if len(saved) >= 2 and all(saved[:2]) else default


class MainWindow(AccountsMixin, LaunchMixin, LiveMixin, QMainWindow):
    def __init__(self, start_hidden: bool = False):
        super().__init__()
        self.setWindowTitle(APP_NAME)
        self.setWindowIcon(app_icon())
        self.resize(store.settings.win_w, store.settings.win_h)
        self.launcher = Launcher()
        # window control: KWin on KDE Plasma, Hyprland / Sway (wm.py) or X11 desktops (x11.py) - None elsewhere
        self.kwin = wm.pick()
        self.launching = False
        self.cancel: Optional[threading.Event] = None
        self._watcher_busy = False
        self._presence_busy = False
        self._quitting = False
        self._link_after_unlock = ""        # a website Play link that came while Cellar was locked
        self._save_warned = 0.0

        # ---------------- left: accounts
        left = QWidget()
        lv = QVBoxLayout(left)
        lv.setContentsMargins(0, 0, 6, 0)
        top = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search accounts...")
        self.search.setClearButtonEnabled(True)
        self.group_filter = QComboBox()
        self.group_filter.setMinimumWidth(130)
        self.sort = QComboBox()
        for k, label in (("Manual", "Your order"), ("Name", "Name"), ("Status", "Status"), ("Last", "Last used"), ("Group", "Group"),
                         ("Usage", "Memory use")):
            self.sort.addItem(label, k)
        top.addWidget(self.search, 1)
        top.addWidget(self.group_filter)
        top.addWidget(self.sort)
        self.view_btns = QButtonGroup(self)
        for i, (name, tip) in enumerate((("Cards", "Accounts as cards"), ("Table", "Accounts as a table"))):
            b = QPushButton(name)
            b.setCheckable(True)
            b.setObjectName("seg")
            b.setToolTip(tip)
            self.view_btns.addButton(b, i)
            top.addWidget(b)
        lv.addLayout(top)

        self.model = AccountModel()
        self.proxy = AccountFilter()
        self.proxy.setSourceModel(self.model)
        self.table = AccountTable()
        self.table.setModel(self.proxy)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(34)
        self.table.setIconSize(QSize(28, 28))
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(False)
        self.table.setWordWrap(False)
        h = self.table.horizontalHeader()
        h.setSectionResizeMode(0, QHeaderView.Interactive)
        h.setSectionResizeMode(2, QHeaderView.Stretch)
        h.resizeSection(0, 210)
        h.resizeSection(1, 80)
        h.resizeSection(3, 104)                         # Usage
        h.resizeSection(4, 130)                         # Game
        h.setSectionResizeMode(5, QHeaderView.ResizeToContents)     # Last used: never cut off
        self.table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self.context_menu)
        self.table.doubleClicked.connect(lambda *_: self.launch_selected())
        self.table.selectionModel().selectionChanged.connect(lambda *_: self.on_selection())
        self.cards = AccountCards()
        self.cards.setModel(self.proxy)
        self.cards.setSelectionModel(self.table.selectionModel())      # one selection for both views
        self.cards.setContextMenuPolicy(Qt.CustomContextMenu)
        self.cards.customContextMenuRequested.connect(lambda pos: self.context_menu(pos, self.cards))
        self.cards.doubleClicked.connect(lambda idx: idx.data(ACCOUNT_ROLE) and self.launch_selected())
        self.cards.setToolTip("Double-click or Enter launches the selected accounts · right-click for more · "
                              "drag accounts to rearrange them")
        for view in (self.table, self.cards):
            view.reorder = self.drop_reorder
            view.can_reorder = lambda: self.sort.currentData() == "Manual"
        self.list_stack = QStackedWidget()
        self.list_stack.addWidget(self.cards)
        self.list_stack.addWidget(self.table)
        self.view_btns.idClicked.connect(self.set_list_view)
        lv.addWidget(self.list_stack, 1)

        add = QToolButton()
        add.setText("Add account")
        add.setObjectName("add_account")
        add.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        add.setPopupMode(QToolButton.InstantPopup)
        m = QMenu(add)
        m.addAction("Log in with browser...", self.add_browser)
        m.addAction("Create a new Roblox account...", self.add_signup)
        m.addAction("Log in with username:password...", self.add_userpass)
        m.addSeparator()
        m.addAction("Paste cookies...", self.add_paste)
        m.addAction("Import cookies from a file...", self.add_file)
        m.addAction("Import the account my Sober is logged in with", self.add_from_sober)
        m.addAction("Import accounts file (Cellar export or Windows accounts.dat)...", self.add_windows_file)
        m.addAction("Export all accounts...", lambda: self.export_accounts(list(store.accounts)))
        m.addSeparator()
        m.addAction("Restore from a backup...", self.restore_backup)
        add.setMenu(m)
        self.add_menu = m
        bar = QHBoxLayout()
        bar.addWidget(add)
        bar.addWidget(btn("Edit", self.edit_selected))
        bar.addWidget(btn("Remove", self.remove_selected))
        bar.addWidget(btn("Details", self.details_selected,
                          tip="Robux, Premium, account age and login state of the selected account(s)"))
        bar.addStretch(1)
        self.account_launch = btn("Launch", self.launch_selected, icon="play", primary=True,
                                  tip="Launch or replace the selected accounts where the Launch tab says (Enter)")
        bar.addWidget(self.account_launch)
        bar.addWidget(btn("Stop", self.stop_selected, tip="Close the selected accounts' Roblox windows"))
        bar.addWidget(btn("Stop all", self.stop_all, tip="Close every Roblox window Cellar started (Ctrl+Shift+S)"))
        lv.addLayout(bar)

        # ---------------- pages
        self.launch_page = LaunchPage(self)
        self.windows_page = WindowsPage(self)
        self.perf_page = PerfPage(self)
        self.presets_page = PresetsPage(self)
        self.macros_page = MacrosPage(self)
        self.auto_settings = AutomationSettings(self)
        self.settings_page = SettingsPage(self)
        self.my_sober_page = MySoberPage(self)
        self.help_page = HelpPage(self)
        self.viewers = {}

        # the log, across the bottom (filter / search / copy above it)
        self.logview = QPlainTextEdit()
        self.logview.setObjectName("log")
        self.logview.setFont(theme.mono_font(max(7.5, self.font().pointSizeF() - 1)))
        self.logview.setReadOnly(True)
        self.logview.setMaximumBlockCount(3000)
        self.logbox = logbox = QWidget()
        av = QVBoxLayout(logbox)
        av.setContentsMargins(0, 4, 0, 0)
        av.setSpacing(4)
        self._log_lines: list = []              # everything this session (the view may show a filtered part)
        self.log_filter = QComboBox()
        self.log_filter.addItem("Everything", "")
        self.log_filter.addItem("Problems only", "!")
        self.log_filter.currentIndexChanged.connect(self._refilter_log)
        self.log_search = QLineEdit()
        self.log_search.setPlaceholderText("Search the log...")
        self.log_search.setClearButtonEnabled(True)
        self.log_search.textChanged.connect(self._refilter_log)
        av.addWidget(row(eyebrow("Log"), self.log_filter, self.log_search,
                         btn("Copy", lambda: QGuiApplication.clipboard().setText(self.logview.toPlainText())),
                         btn("Open log file", lambda: sober.open_folder(paths.LOG_FILE.parent)),
                         btn("Clear", lambda: (self._log_lines.clear(), self.logview.clear())), stretch=False))
        av.addWidget(self.logview, 1)

        # the tools, as tabs next to the account list
        self.tabs = QTabWidget()
        self.tabs.setObjectName("tools")
        self.tab_pages = [("Launch", self.launch_page), ("Presets", self.presets_page), ("Macros", self.macros_page),
                          ("Anti-AFK && rejoin", self.auto_settings), ("Windows", self.windows_page),
                          ("My Sober", self.my_sober_page), ("Performance", self.perf_page),
                          ("Settings", self.settings_page), ("Help", self.help_page)]
        # These three do not scroll by themselves: the tallest one kept the window at 1607 x 1092 or more and the log
        # from growing (it jumped from its smallest size to covering everything).
        plain = (self.presets_page, self.macros_page, self.windows_page)
        for name, page in self.tab_pages:
            self.tabs.addTab(scrolled(page) if page in plain else page, name)
        self.simple_tabs = (self.launch_page, self.auto_settings, self.settings_page, self.help_page)
        self.show_all = btn("Show everything", lambda: self.set_simple_mode(False),
                            tip="Simple mode is on: only the basics show. This brings the other tabs, settings and "
                                "right-click entries back.")
        self.show_all.setObjectName("show_all")
        self.tabs.setCornerWidget(self.show_all, Qt.TopRightCorner)
        # tabs whose options the settings search and Ctrl+K look through
        self.option_pages = [("Settings", self.settings_page), ("Performance", self.perf_page),
                             ("Anti-AFK & rejoin", self.auto_settings), ("Windows", self.windows_page),
                             ("Presets", self.presets_page), ("My Sober", self.my_sober_page)]
        self.tabs.currentChanged.connect(self._page_shown)
        self.accounts_page = left               # show_page(accounts_page) = the list (always on screen)
        # every place the command palette (Ctrl+K) can go to
        self.goto_items = [(name.replace("&&", "and"), page) for name, page in self.tab_pages] + [("Log", logbox)]

        self.hsplit = QSplitter(Qt.Horizontal)
        self.hsplit.addWidget(left)
        self.hsplit.addWidget(self.tabs)
        self.hsplit.setStretchFactor(0, 2)
        self.hsplit.setStretchFactor(1, 3)
        self.hsplit.setChildrenCollapsible(False)       # nothing can be dragged out of sight
        self.hsplit.setSizes(_split(store.settings.split, [600, 900]))
        self.vsplit = QSplitter(Qt.Vertical)
        self.vsplit.addWidget(self.hsplit)
        self.vsplit.addWidget(logbox)
        self.vsplit.setStretchFactor(0, 1)
        self.vsplit.setStretchFactor(1, 0)
        self.vsplit.setChildrenCollapsible(False)
        self.vsplit.setSizes(_split(store.settings.split_v, [760, 170]))

        body = QWidget()
        bv = QVBoxLayout(body)
        bv.setContentsMargins(10, 8, 10, 8)
        bv.addWidget(self.vsplit, 1)
        central = QWidget()
        cv = QVBoxLayout(central)
        cv.setContentsMargins(0, 0, 0, 0)
        cv.setSpacing(0)
        cv.addWidget(self._build_header())
        cv.addWidget(body, 1)
        # the window and its lock screen (password mode: Settings > Security > Lock after)
        self.root = QStackedWidget()
        self.root.addWidget(central)
        self.root.addWidget(self._build_lock())
        self.setCentralWidget(self.root)
        self.locked = False
        self._lock_timer = QTimer(self, singleShot=True, timeout=self.lock)
        QGuiApplication.instance().applicationStateChanged.connect(self._app_state)
        self.setAcceptDrops(True)
        self.sampler = usage.Sampler()

        self.addAction(QAction(self, shortcut=QKeySequence.Find, triggered=lambda: self.search.setFocus()))
        # Enter launches and Delete removes only from the account list: Enter confirms dialogs / fields elsewhere, and
        # Delete in the presets or macros list asked to remove the selected accounts
        for view in (self.table, self.cards):
            for key, fn in (("Return", self.launch_selected), ("Enter", self.launch_selected),
                            ("Delete", self.remove_selected)):
                a = QAction(view, shortcut=QKeySequence(key), triggered=fn)
                a.setShortcutContext(Qt.WidgetShortcut)
                view.addAction(a)
        for key, fn in (("F2", self.edit_selected), ("Ctrl+Shift+S", self.stop_all), ("Ctrl+N", self.add_browser),
                        ("Ctrl+A", lambda: self.table.selectAll()), ("Ctrl+Shift+W", self.open_screen_wall),
                        ("F5", self.presence_tick), ("Ctrl+K", self.open_palette), ("Ctrl+P", self.open_palette),
                        ("Ctrl+L", self.lock)):
            self.addAction(QAction(self, shortcut=QKeySequence(key), triggered=fn))
        for n in range(1, 10):          # Ctrl+1 ... Ctrl+9 = the tabs you see
            self.addAction(QAction(self, shortcut=QKeySequence(f"Ctrl+{n}"),
                                   triggered=lambda _=False, i=n - 1: self._go_tab(i)))

        self.search.textChanged.connect(self.proxy.set_text)
        self.group_filter.currentIndexChanged.connect(lambda *_: self.proxy.set_group(self.group_filter.currentData()))
        self.sort.currentIndexChanged.connect(lambda *_: self.apply_sort())

        log.add_listener(lambda line, replace: ui(lambda: self._append_log(line, replace)))

        # ---------------- tray
        self.tray = None
        if QSystemTrayIcon.isSystemTrayAvailable():
            self.tray = QSystemTrayIcon(app_icon(), self)
            self.tray.setToolTip(APP_NAME)
            tm = QMenu()
            tm.addAction("Show / hide", self.toggle_visible)
            tm.addAction("Launch selected", self.launch_selected)
            tm.addAction("Arrange windows", lambda: self.windows_page.arrange())
            self._tray_missing = tm.addMenu("Launch the missing ones")
            self._tray_missing.aboutToShow.connect(self._fill_tray_missing)
            tm.addAction("Screen wall", self.open_screen_wall)
            tm.addAction("Screenshot all screens", self.screenshot_all)
            tm.addAction("Stop all", self.stop_all)
            tm.addSeparator()
            tm.addAction("Lock", self.lock)
            tm.addAction("Quit", self.quit_app)
            self.tray.setContextMenu(tm)
            self.tray.activated.connect(lambda r: self.toggle_visible() if r == QSystemTrayIcon.Trigger else None)
            self.tray.show()

        # ---------------- timers
        self.t_tick = QTimer(self, timeout=self.tick)
        self.t_tick.start(2000)
        self.t_presence = QTimer(self, timeout=self.presence_tick)
        self.t_watcher = QTimer(self, timeout=self.watcher_tick)
        self.t_afk = QTimer(self, timeout=self.anti_afk_now)
        self.t_audio = QTimer(self, timeout=self.audio_tick)
        self.t_audio.start(5000)
        self.t_schedule = QTimer(self, timeout=self.schedule_tick)
        self.t_schedule.start(30000)
        self.t_health = QTimer(self, timeout=self.health_tick)     # farm health alerts (once a minute)
        self.t_health.start(60000)
        self._health_busy = False
        self.t_friends = QTimer(self, timeout=self.friends_tick)
        self.t_friends.start(60000)
        self.t_logs = QTimer(self, timeout=self.log_tick)     # Roblox logs: joins and kicks within seconds
        self.t_logs.start(4000)
        self._logs_busy = False
        self.launcher.notify = lambda kind, inst, text: ui(lambda: self.desktop_notify(kind, text, inst))
        store.save_failed = lambda what: ui(lambda: self.save_failed(what))
        self.launcher.on_problem = lambda p, a: ui(lambda: self.show_problem(p, a))
        self.launcher.on_join = lambda inst, place, job, ts: ui(lambda: self.joined(inst, place, job, ts))
        self.launcher.on_end = lambda inst, ts: ui(lambda: self.session_ended(inst, ts))
        self.t_updates = QTimer(self, timeout=lambda: (self.check_updates(), self.refresh_versions()))  # runs for days
        self.t_updates.start(6 * 3600 * 1000)
        self.restart_timers()

        self.apply_simple_mode()
        self.refresh_groups()
        self.restore_ui_state()
        self.refresh_accounts()
        self.update_header()
        QTimer.singleShot(300, self.startup)

    def log(self, msg: str) -> None:
        """Thread-safe."""
        log.write(msg)

    _PROBLEM = ("error", "failed", "could not", "kicked", "lost connection", "unexpectedly", "signed out",
                "not found", "crash", "warning", "missing", "refused", "disconnected", "skipped")

    def _log_matches(self, line: str) -> bool:
        f, q = self.log_filter.currentData() or "", self.log_search.text().strip().lower()
        low = line.lower()
        if f == "!" and not any(w in low for w in self._PROBLEM):
            return False
        if f.startswith("@") and f"[{f[1:].lower()}]" not in low:
            return False
        return not q or q in low

    def _refilter_log(self, *_):
        cur = self.log_filter.currentData()
        names = sorted({a.name for a in store.accounts})
        if [self.log_filter.itemData(i) for i in range(2, self.log_filter.count())] != ["@" + n for n in names]:
            self.log_filter.blockSignals(True)
            while self.log_filter.count() > 2:
                self.log_filter.removeItem(2)
            for n in names:
                self.log_filter.addItem(f"Only {n}", "@" + n)
            i = self.log_filter.findData(cur)
            self.log_filter.setCurrentIndex(i if i >= 0 else 0)
            self.log_filter.blockSignals(False)
        self.logview.setPlainText("\n".join(x for x in self._log_lines if self._log_matches(x)))
        self.logview.moveCursor(QTextCursor.End)

    def _append_log(self, line: str, replace: bool) -> None:
        if replace and self._log_lines:
            self._log_lines[-1] = line
        else:
            self._log_lines.append(line)
            del self._log_lines[:-3000]
        if not self._log_matches(line):
            return
        doc = self.logview.document()
        if replace and self.logview.toPlainText():
            c = QTextCursor(doc.lastBlock())
            c.movePosition(QTextCursor.StartOfBlock)
            c.movePosition(QTextCursor.EndOfBlock, QTextCursor.KeepAnchor)
            c.insertText(line)
        else:
            self.logview.appendPlainText(line)
        self.logview.moveCursor(QTextCursor.End)

    def show_page(self, page):
        """Opens the tab a page is on (also a page inside a page). The account list and the log are always on
        screen, so for them this only makes sure the window shows."""
        w = page
        while w is not None:
            parent = w.parentWidget()
            if isinstance(parent, QStackedWidget) and isinstance(parent.parentWidget(), QTabWidget):
                tabs = parent.parentWidget()
                tabs.setTabVisible(tabs.indexOf(w), True)       # asked for by name: also in simple mode
                tabs.setCurrentWidget(w)
            w = parent
        if page is self.logbox:
            self.log_search.setFocus()

    # ---------------------------------------------------------------- simple mode + finding an option
    def _go_tab(self, n: int):
        seen = [i for i in range(self.tabs.count()) if self.tabs.isTabVisible(i)]
        if n < len(seen):
            self.tabs.setCurrentIndex(seen[n])

    def set_simple_mode(self, on: bool):
        store.settings.simple_mode = on
        store.save_settings()
        self.apply_simple_mode()

    def apply_simple_mode(self):
        """Only hides: whatever was set up on the other tabs (macros, schedules, layouts) keeps working."""
        on = store.settings.simple_mode
        if on and self.tabs.currentWidget() not in self.simple_tabs:
            self.tabs.setCurrentWidget(self.launch_page)
        for i in range(self.tabs.count()):
            self.tabs.setTabVisible(i, not on or self.tabs.widget(i) in self.simple_tabs)
        self.show_all.setVisible(on)
        self.settings_page.simple_changed()

    def show_option(self, o: find_settings.Option):
        """Opens the tab (and part) an option is on, scrolls to it and marks it for a moment."""
        self.show_page(o.page)
        # opening a tab can rebuild its rows (My Sober reads its file again): take the one that is there now
        o = next((x for x in find_settings.options(self) if (x.text, x.where) == (o.text, o.where)), None)
        if o is None:
            return
        part = o.page if hasattr(o.page, "reveal") else getattr(o.page, "sections", None)
        if part is not None:
            part.reveal(o.row)
        # a moment later: after the layout made room for it
        QTimer.singleShot(30, lambda: shiboken6.isValid(o.row) and self._mark_option(o.row))

    def _mark_option(self, w: QWidget):
        area = w.parentWidget()
        while area is not None:
            if isinstance(area, QScrollArea):
                area.ensureWidgetVisible(w, 20, 80)
            area = area.parentWidget()
        mark = QWidget(w.parentWidget())
        mark.setObjectName("found")
        mark.setAttribute(Qt.WA_StyledBackground, True)
        mark.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        mark.setGeometry(w.geometry().adjusted(-4, -3, 4, 3))
        mark.show()
        QTimer.singleShot(2500, mark, mark.deleteLater)

    def save_failed(self, what: str):
        """A settings / accounts file could not be written (disk full, read-only folder): say so, at most once a
        minute - it only stood in the log before, and the change was gone at the next start."""
        if time.time() - self._save_warned > 60:
            self._save_warned = time.time()
            self.toast(f"Could not save your {what}: check that there is free disk space and that "
                       f"{paths.DATA_DIR if what == 'accounts' else paths.SETTINGS_FILE.parent} is writable. The log "
                       "has the reason.", "bad")

    def _page_shown(self, *_):
        """A tab was opened: refresh what may be stale."""
        if self.windows_page.isVisible():
            self.windows_page.refresh()
        if self.settings_page.isVisible():
            self.settings_page.update_status()
        if self.my_sober_page.isVisible() and not self.my_sober_page.dirty:
            self.my_sober_page.load()           # Sober's own settings menu may have changed the file

    def reload_pages(self):
        for p in (self.launch_page, self.windows_page, self.perf_page, self.settings_page, self.auto_settings):
            p.load()
        self.restart_timers()

    def apply_theme(self, key: str):
        """Switches the theme right away (Settings > Appearance)."""
        store.settings.theme = key
        store.save_settings()
        theme.apply(key)
        self.update_header()
        self.model.refresh_status()
        self.refresh_groups()                   # colour-tag swatches in the filter follow the theme
        self.table.viewport().update()
        self.on_selection()
        self.settings_page.update_status()
        self.windows_page.preview.update()
        refresh_icons()
        self.log(f"Theme: {theme.current().name}.")

    def _fill_tray_missing(self):
        """Tray > Launch the missing ones: every account / each group, counting what is not running now."""
        m = self._tray_missing
        m.clear()
        groups = [("Every account", "", list(store.accounts))] + [
            (f"Group '{g}'", f"group '{g}'", [a for a in store.accounts if a.group == g])
            for g in sorted({a.group for a in store.accounts if a.group})]
        for label, what, accs in groups:
            n = sum(1 for a in accs if a.id not in self.model.running)
            act = m.addAction(f"{label} ({n} not running)",
                              lambda accs=accs, what=what: self.launch_missing(accs, what))
            act.setEnabled(n > 0)

    def restart_timers(self):
        s = store.settings
        self.t_presence.start(max(15, s.presence_sec) * 1000) if s.show_presence else self.t_presence.stop()
        self.t_watcher.start(max(15, s.watcher_sec) * 1000)
        self.t_afk.start(max(1, s.anti_afk_min) * 60000) if s.anti_afk else self.t_afk.stop()


    # ---------------------------------------------------------------- header
    def _build_header(self) -> QWidget:
        """Cellar, the live numbers (running / CPU / memory), and at the right the update button and the
        multi-instance state."""
        bar = QWidget()
        bar.setObjectName("topbar")
        bar.setAttribute(Qt.WA_StyledBackground, True)
        h = QHBoxLayout(bar)
        h.setContentsMargins(16, 8, 16, 8)
        h.setSpacing(28)
        brand = QHBoxLayout()
        brand.setSpacing(8)
        logo = QLabel()
        logo.setPixmap(app_icon().pixmap(34, 34))
        brand.addWidget(logo)
        name = QLabel(APP_NAME)
        name.setObjectName("brand")
        brand.addWidget(name)
        h.addLayout(brand)
        # A rule between the name and the numbers: without it "Cellar" (as big as the values, on their line)
        # read like a fourth number with no caption, packed closer to RUNNING than the numbers are to each other.
        rule = QWidget()
        rule.setObjectName("topbar_rule")
        rule.setAttribute(Qt.WA_StyledBackground, True)
        rule.setFixedSize(1, 36)
        h.addWidget(rule, 0, Qt.AlignVCenter)
        self.stat_run = StatBlock("Running", "Accounts running now / all your accounts.")
        self.stat_cpu = StatBlock("CPU", "CPU used by everything Cellar runs for your accounts: their Sober clients,\n"
                                         "network helpers and invisible screens. 100% = every core of this PC busy.")
        self.stat_mem = StatBlock("Memory", "Memory used by the same, from the kernel's own accounting\n"
                                            "(file cache the kernel can drop at once is not counted).")
        for st in (self.stat_run, self.stat_cpu, self.stat_mem):
            h.addWidget(st)
        h.addStretch(1)
        self.versions = ""          # "Sober 1.x · Roblox 2.x", filled in by startup()
        self.update_btn = btn("", self.show_update, primary=True)
        self.update_btn.setVisible(False)
        self.new_release = None
        h.addWidget(self.update_btn, 0, Qt.AlignVCenter)
        self.st_multi = QLabel()
        self.st_multi.setObjectName("pill")
        self.st_multi.setToolTip("Multi-instance gives every account its own isolated Sober, so many can run at "
                                 "once (Settings).")
        h.addWidget(self.st_multi, 0, Qt.AlignVCenter)
        return bar

    # ---------------------------------------------------------------- lock (password mode)
    def _build_lock(self) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)
        v.addStretch(2)
        logo = QLabel()
        logo.setPixmap(app_icon().pixmap(72, 72))
        logo.setAlignment(Qt.AlignCenter)
        v.addWidget(logo)
        t = QLabel("Cellar is locked")
        t.setObjectName("brand")
        t.setAlignment(Qt.AlignCenter)
        v.addWidget(t)
        sub = QLabel("Your accounts keep running. Enter the password of your accounts file to see them again.")
        sub.setObjectName("stat_sub")
        sub.setAlignment(Qt.AlignCenter)
        v.addWidget(sub)
        self.lock_pw = QLineEdit()
        self.lock_pw.setEchoMode(QLineEdit.Password)
        self.lock_pw.setPlaceholderText("Password")
        self.lock_pw.setFixedWidth(320)
        self.lock_pw.returnPressed.connect(self.unlock)
        self.lock_err = QLabel("")
        self.lock_err.setAlignment(Qt.AlignCenter)
        h = QHBoxLayout()
        h.addStretch(1)
        h.addWidget(self.lock_pw)
        h.addWidget(btn("Unlock", self.unlock, primary=True))
        h.addStretch(1)
        v.addLayout(h)
        v.addWidget(self.lock_err)
        v.addStretch(3)
        return w

    def _app_state(self, state):
        """Count the time in the background: the lock comes after Settings > Security > Lock after."""
        mins = store.settings.lock_after_min
        if state == Qt.ApplicationActive or not mins or store.password is None:
            self._lock_timer.stop()
        elif not self._lock_timer.isActive():
            self._lock_timer.start(mins * 60000)

    def lock(self):
        """Hides the accounts behind the password (password mode only). Running accounts keep running."""
        if self.locked or store.password is None:
            if store.password is None and not self.locked:
                self.toast("Locking needs a password on your accounts file (Settings > Security).", "warn")
            return
        from .common import Dialog
        for d in QApplication.topLevelWidgets():          # Edit account & co. show cookies: close them
            if isinstance(d, Dialog) and d.isVisible():
                d.reject()
        self.locked = True
        for a in self.actions():                          # F2 / Delete / Ctrl+K would still work behind it
            a.setEnabled(a.shortcut().toString() == "")
        self.root.setCurrentIndex(1)
        self.lock_pw.clear()
        self.lock_err.setText("")
        self.lock_pw.setFocus()
        log.write("Cellar locked (your accounts keep running).")

    def unlock(self):
        import hmac
        if not self.locked:
            return
        given = self.lock_pw.text()
        if store.password is None or not hmac.compare_digest(given.encode(), store.password.encode()):
            self.lock_pw.clear()
            self.lock_err.setText(theme.span("bad", "That is not the password."))
            return
        self.locked = False
        for a in self.actions():
            a.setEnabled(True)
        self.root.setCurrentIndex(0)
        self.lock_pw.clear()
        log.write("Cellar unlocked.")
        link, self._link_after_unlock = self._link_after_unlock, ""
        if link:
            QTimer.singleShot(0, lambda: self.open_play_link(link))

    def startup(self):
        s = store.settings
        self.log(f"{APP_NAME} {__version__} by {AUTHOR} - data in {paths.DATA_DIR}")
        store.apply_main_full_quality()
        for n in store.notices:
            self.log(n)
        store.notices.clear()
        if not s.sober.initialized:
            main = sober.main_sober_settings()
            for k in ("use_opengl", "graphics_optimization_mode", "enable_gamemode", "close_on_leave",
                      "discord_rpc_enabled", "server_location_indicator_enabled", "enable_hidpi"):
                if k in main:
                    setattr(s.sober, k, main[k])
            s.sober.initialized = True
            store.save_settings()
            self.perf_page.load()
        if not sober.sober_installed():
            self.log("Sober is not installed. Install it with:  flatpak install flathub org.vinegarhq.Sober")
        elif s.multi_instance and not sober.multi_instance_support()[0]:
            self.log("Multi-instance needs 'pasta' (package passt). Until it is installed only one window can run at a time.")
        if self.kwin is None or not self.kwin.available():
            self.log("No window control found: the Windows page (layouts) and anti-AFK for normal windows need KDE "
                     "Plasma, Hyprland, Sway or an X11 desktop (XFCE, Cinnamon, MATE...).")
        self.launcher.adopt_running(self.log)
        # sessions of clients that closed while Cellar was not running end when Cellar last quit
        if sessions.close_missing(s.history, {i.account.id for i in self.launcher.alive_instances()},
                                  now=s.last_quit or None):
            store.save_settings()
        if not store.accounts:
            self.log("No accounts yet - use 'Add account' (browser login, cookies, or import from your Sober).")
        if not s.first_run_done:
            if store.accounts:          # an install from before the setup existed: nothing to set up
                s.first_run_done = True
                store.save_settings()
            else:
                QTimer.singleShot(300, self.run_setup)
        if s.check_logins_at_startup and store.accounts:
            self.check_logins()
        self.fetch_avatars()
        self.presence_tick()
        self.whats_new()
        self.check_updates()
        self.refresh_versions()
        if s.startup_preset:
            p = self.presets_page.find(s.startup_preset)
            if p:
                self.log(f"Running startup preset '{p.name}' in 4 seconds...")
                QTimer.singleShot(4000, lambda: self.presets_page.run(p))

    # ------------------------------------------------------------ updates

    def run_setup(self):
        from .setup_wizard import SetupWizard
        if not self.isVisible():
            self.show()
        SetupWizard(self).exec()
        self.settings_page.update_status()

    def toggle_visible(self):
        if self.isVisible() and not self.isMinimized():
            self.hide()
        else:
            self.showNormal()
            self.raise_()
            self.activateWindow()

    def save_geometry(self):
        s = store.settings
        s.win_w, s.win_h = self.width(), self.height()
        s.split = self.hsplit.sizes()
        s.split_v = self.vsplit.sizes()
        s.ui_sort = self.sort.currentData() or "Manual"
        s.ui_header = bytes(self.table.horizontalHeader().saveState().toBase64()).decode()
        store.save_settings()

    def restore_ui_state(self):
        s = store.settings
        self.set_list_view(1 if s.accounts_view == "table" else 0)
        i = self.sort.findData(s.ui_sort)
        if i >= 0:
            self.sort.setCurrentIndex(i)
        self.tabs.setCurrentIndex(0)            # always start on Launch
        if s.ui_header:
            from PySide6.QtCore import QByteArray
            self.table.horizontalHeader().restoreState(QByteArray.fromBase64(s.ui_header.encode()))

    def set_list_view(self, i: int):
        """0 = cards, 1 = table (remembered)."""
        self.list_stack.setCurrentIndex(i)
        self.view_btns.button(i).setChecked(True)
        store.settings.accounts_view = "table" if i else "cards"
        store.save_settings()

    def restart_app(self):
        """Starts a fresh Cellar once this one has quit (running accounts keep running and are picked up again).
        The new process inherits this one's environment, so it runs the same way (Nix wrapper, dev shell...).
        It waits for this process to be gone (at most 15 s): quitting can take seconds while background jobs finish,
        and two Cellars must never run at once (accounts file, adopting the running clients)."""
        import shlex
        import subprocess
        import sys
        a0 = sys.argv[0]
        argv = ([sys.executable, "-m", "cellar"] if a0.endswith("__main__.py") or not os.path.isfile(a0)
                else [sys.executable, a0])
        argv += [x for x in sys.argv[1:] if x == "--minimized"]
        wait = f"i=0; while kill -0 {os.getpid()} 2>/dev/null && [ $i -lt 150 ]; do sleep 0.1; i=$((i+1)); done; "
        subprocess.Popen(["sh", "-c", wait + "exec " + shlex.join(argv)], cwd=os.getcwd(),
                         start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.hide()                     # hidden: quitting does not ask about the running accounts (they stay)
        self.quit_app()

    # ---------------------------------------------------------------- drop files onto the window
    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls() or e.mimeData().hasText():
            e.acceptProposedAction()

    def dropEvent(self, e):
        """Cookie files / pasted cookie text add accounts; an accounts file (.dat) is imported."""
        from pathlib import Path
        from .. import util
        md = e.mimeData()
        texts, dats = [], []
        for u in md.urls() if md.hasUrls() else []:
            f = Path(u.toLocalFile())
            try:
                if f.suffix.lower() == ".dat":
                    dats.append(f)
                elif f.is_file() and f.stat().st_size < 2 * 2**20:
                    texts.append(f.read_text(errors="replace"))
            except OSError:
                pass
        if md.hasText() and not md.hasUrls():
            texts.append(md.text())
        for f in dats:
            self.add_windows_file(str(f))
        cookies = list(dict.fromkeys(c for t in texts for c in util.extract_cookies(t)))
        if cookies:
            self.add_cookies(cookies)
        elif texts and not dats:
            self.toast("No Roblox cookies in what you dropped.", "warn")

    def open_palette(self):
        from .palette import Palette
        Palette(self).exec()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._layout_toasts()

    def closeEvent(self, e):
        if self._quitting:              # quit() closes the windows: already asked
            return
        self.save_geometry()
        if store.settings.close_to_tray and self.tray is not None:
            e.ignore()
            self.hide()
            if not getattr(self, "_told_tray", False):
                self._told_tray = True
                self.tray.showMessage(APP_NAME, "Still running in the tray (watcher, anti-AFK). Right-click the icon to quit.")
            return
        if not self.quit_app():
            e.ignore()

    def quit_app(self) -> bool:
        """False = cancelled."""
        alive = self.launcher.alive_instances()
        close_them = False
        if alive and self.isVisible():
            pick = choose(self, "Quit", f"{len(alive)} Sober window(s) started by this app are running.\n\nKeep them "
                          "running (Cellar picks them up again next start), or close them too?",
                          ["Keep them running", "Close them too"])
            if pick < 0:
                return False
            close_them = pick == 1
        self._quitting = True
        store.settings.last_quit = time.time()
        self.save_geometry()
        for i in self.launcher.snapshot():      # nobody wakes them up once Cellar is gone
            if i.frozen and i.pid:
                i.frozen = False
                sober.freeze(i.pid, False)
        for i in alive:                         # last time Cellar sees them: they may close while it is gone
            i.account.last_used = time.time()
        if alive:
            store.save_accounts()
        if close_them:
            self.launcher.stop_all(self.log)
        if self.tray:
            self.tray.hide()
        QApplication.instance().quit()
        return True
