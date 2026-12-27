"""Every option on the tabs, found by its words: the search field on the Settings tab and Ctrl+K.

The list is read from the widgets themselves (each labelled row of each box), so a new option is findable without
being registered anywhere."""

from dataclasses import dataclass
from typing import List

from PySide6.QtWidgets import (QAbstractButton, QComboBox, QFormLayout, QGroupBox, QLabel, QLineEdit, QPlainTextEdit,
                               QSpinBox, QWidget)

_INPUTS = (QAbstractButton, QComboBox, QLineEdit, QPlainTextEdit, QSpinBox)


@dataclass
class Option:
    text: str           # what the row says ("FPS cap")
    where: str          # "Performance > Frame rate (alts)"
    page: QWidget
    row: QWidget        # to scroll to and mark
    words: str          # everything it is found by, lower case


def _inputs(w: QWidget) -> list:
    return ([w] if isinstance(w, _INPUTS) else []) + [c for t in _INPUTS for c in w.findChildren(t)]


def options(mw) -> List[Option]:
    out: List[Option] = []
    for tab, page in mw.option_pages:
        for box in page.findChildren(QGroupBox):
            form = box.layout()
            if not isinstance(form, QFormLayout):
                continue
            for r in range(form.rowCount()):
                items = [form.itemAt(r, role) for role in (QFormLayout.LabelRole, QFormLayout.FieldRole,
                                                           QFormLayout.SpanningRole)]
                label, field, span = [i.widget() if i else None for i in items]
                w = field or span
                if w is None:
                    continue
                inputs = _inputs(w)
                buttons = [i.text() for i in inputs if isinstance(i, QAbstractButton) and i.text()]
                text = label.text() if isinstance(label, QLabel) else buttons[0] if buttons else ""
                if not inputs or not text:          # an explanation, not an option
                    continue
                # "Clear download cache  (1.2 GB)": the size comes later, the option is still the same one
                text = text.replace("&&", "&").split("  (")[0]
                where = f"{tab} > {box.title()}"
                words = " ".join([text, where, *buttons, w.toolTip(), *(i.toolTip() for i in inputs)]).lower()
                out.append(Option(text, where, page, w, words))
    return out


def find(opts: List[Option], query: str) -> List[Option]:
    """Every word has to occur; options that say it themselves come before those that only explain it."""
    words = query.lower().split()
    hits = [o for o in opts if words and all(w in o.words for w in words)]
    return sorted(hits, key=lambda o: (-sum(w in o.text.lower() for w in words),
                                       -sum(w in o.where.lower() for w in words)))
