"""Schedules list + dialog, shared by the Presets tab (run a preset) and the Macros tab (run a macro on some
background accounts). Timing rules live in schedule.py."""

from typing import Callable, List

from PySide6.QtCore import QTime, Qt
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialogButtonBox, QFormLayout, QHBoxLayout, QLabel, QListWidget,
                               QListWidgetItem, QTimeEdit, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

from .. import store, theme
from .common import Dialog, btn, row

DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


def days_text(days: List[int]) -> str:
    return "every day" if len(days) == 7 else ", ".join(DAYS[d] for d in sorted(days)) or "never"


def _accounts_text(ids: List[str]) -> str:
    names = [a.name for a in store.accounts if a.id in ids]
    return ", ".join(names[:3]) + (f" +{len(names) - 3}" if len(names) > 3 else "") if names else "(none)"


class ScheduleBox(QWidget):
    """The list of one kind of schedule with Add / Edit / Remove. macro=False: store.settings.schedules (presets);
    macro=True: store.settings.macro_schedules. new() returns a fresh schedule or None (with its own message)."""

    def __init__(self, macro: bool, new: Callable[[], object]):
        super().__init__()
        self.macro, self.new = macro, new
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["On", "Macro" if macro else "Preset", "Start", "Stop", "Days"]
                                  + (["Accounts"] if macro else []))
        self.tree.setRootIsDecorated(False)
        self.tree.setMaximumHeight(140)
        self.tree.itemChanged.connect(self._toggled)
        self.tree.itemDoubleClicked.connect(lambda *_: self.edit())
        v.addWidget(self.tree)
        v.addWidget(row(btn("Add...", self.add), btn("Edit...", self.edit), btn("Remove", self.remove)))
        self.fill()

    def items(self) -> list:
        return store.settings.macro_schedules if self.macro else store.settings.schedules

    def fill(self):
        self.tree.blockSignals(True)
        self.tree.clear()
        for sc in self.items():
            cols = ["", sc.macro if self.macro else sc.preset, sc.start, sc.stop or "-", days_text(sc.days)]
            if self.macro:
                cols.append(_accounts_text(sc.accounts))
            it = QTreeWidgetItem(cols)
            it.setCheckState(0, Qt.Checked if sc.enabled else Qt.Unchecked)
            it.setData(0, Qt.UserRole, sc)
            self.tree.addTopLevelItem(it)
        self.tree.blockSignals(False)

    def _toggled(self, it, col):
        if col == 0:
            it.data(0, Qt.UserRole).enabled = it.checkState(0) == Qt.Checked
            store.save_settings()

    def add(self):
        sc = self.new()
        if sc is not None and ScheduleDialog(self, sc, self.macro).exec():
            self.items().append(sc)
            store.save_settings()
            self.fill()

    def edit(self):
        it = self.tree.currentItem()
        if it and ScheduleDialog(self, it.data(0, Qt.UserRole), self.macro).exec():
            store.save_settings()
            self.fill()

    def remove(self):
        it = self.tree.currentItem()
        if it:
            self.items().remove(it.data(0, Qt.UserRole))
            store.save_settings()
            self.fill()


class ScheduleDialog(Dialog):
    def __init__(self, parent, sc, macro: bool = False):
        super().__init__(parent)
        self.sc, self.macro = sc, macro
        self.setWindowTitle("Schedule a macro" if macro else "Schedule a preset")
        f = QFormLayout(self)
        self.what = QComboBox()
        self.what.addItems([x.name for x in (store.settings.macros if macro else store.settings.presets)])
        self.what.setCurrentText(sc.macro if macro else sc.preset)
        f.addRow("Run macro" if macro else "Run preset", self.what)
        self.accs = None
        if macro:
            # background accounts (only they can run macros), and any already picked that no longer are
            self.accs = QListWidget()
            self.accs.setMaximumHeight(160)
            for a in store.accounts:
                if a.background or a.id in sc.accounts:
                    it = QListWidgetItem(a.name + ("" if a.background else "  (not in background mode)"))
                    it.setFlags(it.flags() | Qt.ItemIsUserCheckable)
                    it.setCheckState(Qt.Checked if a.id in sc.accounts else Qt.Unchecked)
                    it.setData(Qt.UserRole, a.id)
                    self.accs.addItem(it)
            f.addRow("On", self.accs if self.accs.count() else
                     QLabel("No account is in background mode yet (Edit account > Run in the background)."))
        self.start = QTimeEdit(QTime.fromString(sc.start, "HH:mm"))
        self.start.setDisplayFormat("HH:mm")
        f.addRow("At", self.start)
        self.has_stop = QCheckBox("Stop the macro at" if macro else "Stop its accounts at")
        self.has_stop.setChecked(bool(sc.stop))
        self.stop = QTimeEdit(QTime.fromString(sc.stop or "02:00", "HH:mm"))
        self.stop.setDisplayFormat("HH:mm")
        self.stop.setEnabled(bool(sc.stop))
        self.has_stop.toggled.connect(self.stop.setEnabled)
        f.addRow(self.has_stop, self.stop)
        days = QHBoxLayout()
        self.days = []
        for i, d in enumerate(DAYS):
            c = QCheckBox(d)
            c.setChecked(i in sc.days)
            self.days.append(c)
            days.addWidget(c)
        f.addRow("Days", days)
        if macro:
            f.addRow(QLabel("The accounts have to be running by then (a preset schedule can start them).\n"
                            "Accounts that are not running are skipped and named in the log."))
        self.err = QLabel("")
        f.addRow(self.err)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(self._ok)
        bb.rejected.connect(self.reject)
        f.addRow(bb)

    def _ok(self):
        start = self.start.time().toString("HH:mm")
        stop = self.stop.time().toString("HH:mm") if self.has_stop.isChecked() else ""
        ids = ([self.accs.item(i).data(Qt.UserRole) for i in range(self.accs.count())
                if self.accs.item(i).checkState() == Qt.Checked] if self.accs is not None else [])
        # equal times: the stop counts as the end of the day before's run and fired the minute it started
        if stop == start:
            self.err.setText(theme.span("bad", "The stop time has to differ from the start time."))
            return
        if not self.what.currentText():
            self.err.setText(theme.span("bad", "Save a macro first." if self.macro else "Save a preset first."))
            return
        if self.macro and not ids:
            self.err.setText(theme.span("bad", "Tick at least one account."))
            return
        sc = self.sc
        if self.macro:
            sc.macro, sc.accounts = self.what.currentText(), ids
        else:
            sc.preset = self.what.currentText()
        sc.start, sc.stop = start, stop
        sc.days = [i for i, c in enumerate(self.days) if c.isChecked()]
        sc.last_start = sc.last_stop = ""
        self.accept()
