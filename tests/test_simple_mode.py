"""Simple mode, the short right-click menu, finding settings, and edits / questions that used to get lost."""
import time
import types
from unittest import mock

from PySide6.QtGui import QAction, QCloseEvent
from PySide6.QtWidgets import QGroupBox

from cellar import store
from cellar.models import Macro, MacroSchedule
from cellar.ui import accounts, find_settings, macros_page, main_window, palette
from tests import test_launch_controls


class Window(test_launch_controls.LaunchControls):
    """The off-screen main window of LaunchControls, without running its tests again."""

    def shown_tabs(self):
        t = self.w.tabs
        return [t.tabText(i).replace('&&', '&') for i in range(t.count()) if t.isTabVisible(i)]

    def menu(self):
        """{entry: [entries of its submenu]} of the right-click menu of the first account."""
        out = {}

        def read(m, _pos):
            for a in m.actions():
                if a.text():
                    out[a.text()] = [x.text() for x in a.menu().actions() if x.text()] if a.menu() else []
        pos = self.w.table.visualRect(self.w.table.model().index(0, 0)).center()
        with mock.patch.object(accounts, 'popup', side_effect=read):
            self.w.context_menu(pos)
        return out


for _name in [n for n in dir(Window) if n.startswith('test_')]:
    setattr(Window, _name, None)


class SimpleMode(Window):
    def test_tabs_and_back(self):
        every = self.shown_tabs()
        self.assertEqual(len(every), 9)
        self.w.tabs.setCurrentWidget(self.w.macros_page)
        self.w.set_simple_mode(True)
        self.assertEqual(self.shown_tabs(), ['Launch', 'Anti-AFK & rejoin', 'Settings', 'Help'])
        self.assertIs(self.w.tabs.currentWidget(), self.w.launch_page)
        self.w._go_tab(2)                                       # Ctrl+3 = the third tab you see
        self.assertIs(self.w.tabs.currentWidget(), self.w.settings_page)
        self.w.show_page(self.w.macros_page)                    # opened by name from Ctrl+K
        self.assertTrue(self.w.macros_page.isVisibleTo(self.w))
        self.w.show_all.click()
        self.assertEqual(self.shown_tabs(), every)
        self.assertFalse(store.settings.simple_mode)

    def test_menu_is_short(self):
        full = self.menu()
        self.assertLessEqual(len(full), 13)
        self.assertIn('Copy cookie', full['More'])
        self.assertIn('Pin to top', full['Organise'])
        store.settings.simple_mode = True
        simple = self.menu()
        self.assertLessEqual(len(simple), 8)
        for gone in ('More', 'Organise', 'Screen mode', 'Run macro'):
            self.assertNotIn(gone, simple)
        for kept in ('Launch', 'Stop', 'Edit...', 'Remove'):
            self.assertIn(kept, simple)


class FindSettings(Window):
    def test_every_option_can_be_found_and_shown(self):
        self.w.show()
        opts = find_settings.options(self.w)
        self.assertGreater(len(opts), 40)
        self.w.set_simple_mode(True)
        for o in opts:
            self.w.show_option(o)
            self.app.processEvents()
            now = [x for x in find_settings.options(self.w) if (x.text, x.where) == (o.text, o.where)]
            self.assertTrue(now and now[0].row.isVisible(), f'{o.where}: {o.text}')

    def test_a_button_that_gets_its_size_later_is_still_found(self):
        self.w.show()
        o = next(x for x in find_settings.options(self.w) if 'download cache' in x.text)
        for b in self.w.my_sober_page.clean_btns.values():
            b.setText(b.text() + '  (12 MB)')
        self.w.show_option(o)
        self.assertTrue(o.row.isVisible())
        self.assertIn((o.text, o.where), [(x.text, x.where) for x in find_settings.options(self.w)])

    def test_every_box_is_in_a_part(self):
        for page in (self.w.settings_page, self.w.perf_page):
            boxes = [b for _, part in page.sections.parts for b in part]
            self.assertEqual(set(page.findChildren(QGroupBox)), set(boxes))

    def test_search_words(self):
        hits = find_settings.find(find_settings.options(self.w), 'fps')
        self.assertIn('fps', hits[0].text.lower())
        self.assertEqual(find_settings.find(find_settings.options(self.w), 'zzz nothing'), [])
        page = self.w.settings_page
        page.find.setText('max windows')
        self.assertIs(page.views.currentWidget(), page.found)
        page._open_found(page.found.item(0))
        self.assertIs(page.views.currentWidget(), page.sections)

    def test_ctrl_k_finds_them_too(self):
        p = palette.Palette(self.w)
        self.addCleanup(p.deleteLater)
        self.assertTrue(any('Simple mode' in c[0] for c in p.cmds))
        self.assertEqual(len(p.options), len(find_settings.options(self.w)))


class NothingLost(Window):
    def macros(self):
        store.settings.macros[:] = [Macro(name='A', text='tap f'), Macro(name='B', text='tap g')]
        page = self.w.macros_page
        page.load('A')
        return page

    def test_macro_edits_survive_looking_at_another_one(self):
        page = self.macros()
        page.text.setPlainText('tap f\nwait 100')
        page.load('B')
        self.assertEqual(page.text.toPlainText(), 'tap g')
        self.assertFalse(page.unsaved.isVisibleTo(page))
        page.load('A')
        self.assertEqual(page.text.toPlainText(), 'tap f\nwait 100')
        self.assertTrue(page.unsaved.isVisibleTo(page))
        self.assertEqual(store.settings.macros[0].text, 'tap f')            # still not saved by itself

    def test_macro_delete_asks_and_cleans_up(self):
        page = self.macros()
        self.accs[0].auto_macro = 'A'
        store.settings.macro_schedules[:] = [MacroSchedule(macro='A'), MacroSchedule(macro='B')]
        with mock.patch.object(macros_page, 'ask', return_value=False):
            page._delete()
        self.assertEqual(len(store.settings.macros), 2)
        with mock.patch.object(macros_page, 'ask', return_value=True), mock.patch.object(store, 'save_accounts'):
            page._delete()
        self.assertEqual([m.name for m in store.settings.macros], ['B'])
        self.assertEqual([s.macro for s in store.settings.macro_schedules], ['B'])
        self.assertEqual(self.accs[0].auto_macro, '')

    def test_quit_can_be_cancelled(self):
        self.w.show()
        store.settings.close_to_tray = False
        inst = types.SimpleNamespace(frozen=False, account=self.accs[0])
        with mock.patch.object(self.w.launcher, 'alive_instances', return_value=[inst]), \
                mock.patch.object(main_window, 'choose', return_value=-1), \
                mock.patch.object(self.w.launcher, 'stop_all') as stop:
            e = QCloseEvent()
            self.w.closeEvent(e)
        self.assertFalse(e.isAccepted())
        self.assertFalse(self.w._quitting)
        stop.assert_not_called()

    def test_play_link_waits_for_the_password(self):
        with mock.patch.object(self.w, 'open_play_link') as opened:
            self.w._link_after_unlock = 'roblox://placeId=1'
            self.w.locked = True
            self.w.lock_pw.setText('fake')
            with mock.patch.object(store, 'password', 'fake'):
                self.w.unlock()
            self.app.processEvents()
        opened.assert_called_once_with('roblox://placeId=1')

    def test_save_failure_is_told_once_a_minute(self):
        with mock.patch.object(self.w, 'toast') as toast:
            self.w.save_failed('settings')
            self.w.save_failed('settings')
        self.assertEqual(toast.call_count, 1)
        self.w._save_warned = time.time() - 61
        with mock.patch.object(self.w, 'toast') as toast:
            self.w.save_failed('accounts')
        self.assertEqual(toast.call_count, 1)

    def test_delete_key_belongs_to_the_account_list(self):
        keys = [a.shortcut().toString() for a in self.w.actions() if isinstance(a, QAction)]
        self.assertNotIn('Del', keys)
        self.assertIn('Del', [a.shortcut().toString() for a in self.w.table.actions()])
