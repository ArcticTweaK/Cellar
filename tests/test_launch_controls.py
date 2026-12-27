"""Launch/relaunch labels must follow the selection and the live client state in both views."""
import unittest
from types import SimpleNamespace
from unittest import mock

from PySide6.QtCore import QCoreApplication, QEvent, QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from cellar import store, util
from cellar.models import Account, AppSettings, Instance, LaunchSpec
from cellar.ui import accounts, common, main_window


class LaunchControls(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        common.init_threading()

    def setUp(self):
        self.accs = [Account(username='one'), Account(username='two')]
        for patch in (mock.patch.object(store, 'accounts', self.accs),
                      mock.patch.object(store, 'settings', AppSettings()),
                      mock.patch.object(store, 'loaded', False),
                      mock.patch.object(store, 'save_settings'),
                      mock.patch.object(store, 'key_location', return_value='test keyring'),
                      mock.patch('cellar.sober.scan', return_value=[]),
                      mock.patch.object(main_window.wm, 'pick', return_value=None),
                      mock.patch.object(main_window.MainWindow, 'startup'),
                      mock.patch('cellar.ui.launch_pages.bg'),
                      mock.patch('cellar.sober.sober_installed', return_value=False),
                      mock.patch('cellar.sober.multi_instance_support', return_value=(False, 'test'))):
            patch.start()
            self.addCleanup(patch.stop)
        self.w = main_window.MainWindow()
        self.addCleanup(self.cleanup_window)
        self.w.select_accounts(self.accs[:1])

    def cleanup_window(self):
        self.w.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)

    def test_labels_follow_offline_running_and_mixed_selection(self):
        self.assertEqual(self.w.account_launch.text(), 'Launch')
        self.w.model.running = {self.accs[0].id}
        self.w.refresh_launch_action()
        self.assertEqual(self.w.account_launch.text(), 'Relaunch')
        self.assertTrue(self.w.launch_page.b_launch.toolTip().startswith('Relaunch 1 account'))
        self.w.select_accounts(self.accs)
        self.assertEqual(self.w.account_launch.text(), 'Launch / relaunch')
        self.w.set_launching(True)
        self.assertFalse(self.w.account_launch.isEnabled())
        self.w.set_launching(False)
        self.assertTrue(self.w.account_launch.isEnabled())

    def click(self, view, row, mod=Qt.NoModifier):
        pos = view.visualRect(view.model().index(row, 0)).center()
        QTest.mouseClick(view.viewport(), Qt.LeftButton, mod, pos)

    def test_shift_click_after_the_list_refreshed(self):
        self.accs += [Account(username='three'), Account(username='four'), Account(username='five')]
        self.w.refresh_accounts()
        self.w.show()
        for i, view in enumerate((self.w.cards, self.w.table)):
            self.w.view_btns.button(i).click()
            self.app.processEvents()
            self.click(view, 2)
            self.w.refresh_accounts()               # used to forget the last click: all five / none at all
            self.app.processEvents()
            self.click(view, 3, Qt.ShiftModifier)
            self.assertEqual([a.name for a in self.w.selected_accounts()], ['three', 'four'])
            self.click(view, 1, Qt.ShiftModifier)   # the range still turns around the first click
            self.assertEqual([a.name for a in self.w.selected_accounts()], ['two', 'three'])
            self.w.table.clearSelection()
            self.click(view, 3, Qt.ShiftModifier)   # nothing selected: only the clicked one
            self.assertEqual([a.name for a in self.w.selected_accounts()], ['four'])

    def test_no_divider_hides_its_side(self):
        self.w.resize(1300, 800)
        self.w.show()
        self.app.processEvents()
        self.assertLessEqual(self.w.width(), 1300)      # Presets / Macros used to force about 1600 x 1090
        self.assertLessEqual(self.w.height(), 800)
        self.assertGreater(self.w.vsplit.height() - self.w.hsplit.minimumSizeHint().height(), 250)     # log can grow
        for split in (self.w.vsplit, self.w.hsplit):
            for to in (0, 5000):
                split.moveSplitter(to, 1)
                self.assertGreater(min(split.sizes()), 60)     # it was 0; the exact size depends on the fonts

    def test_a_side_hidden_by_an_older_version_comes_back(self):
        self.assertEqual(main_window._split([0, 996], [760, 170]), [760, 170])
        self.assertEqual(main_window._split([], [760, 170]), [760, 170])
        self.assertEqual(main_window._split([500, 300], [760, 170]), [500, 300])

    def test_context_menu_names_the_action_and_disables_it_during_launch(self):
        self.w.model.running = {self.accs[0].id}
        with mock.patch.object(accounts, 'popup') as popup:
            self.w.context_menu(QPoint())
            menu = popup.call_args.args[0]
            self.assertEqual(menu.actions()[0].text(), 'Relaunch')
            menu.deleteLater()
        self.w.set_launching(True)
        with mock.patch.object(accounts, 'popup') as popup:
            self.w.context_menu(QPoint())
            menu = popup.call_args.args[0]
            self.assertFalse(menu.actions()[0].isEnabled())
            menu.deleteLater()

    def test_stop_macro_only_while_a_macro_runs(self):
        # a macro with a fixed number of rounds that has finished must not offer "Stop macro" any more
        inst = SimpleNamespace(screen=object(), macro=SimpleNamespace(running=False), frozen=False)
        texts = []
        for running in (False, True):
            inst.macro.running = running
            with mock.patch.object(self.w.launcher, 'instances_of', return_value=[inst]), \
                    mock.patch.object(self.w.launcher, 'is_alive', return_value=False), \
                    mock.patch.object(accounts, 'popup') as popup:
                self.w.context_menu(QPoint())
                menu = popup.call_args.args[0]
                texts.append([a.text() for a in menu.actions()])
                menu.deleteLater()
        self.assertIn('Run macro', texts[0])
        self.assertNotIn('Stop macro', texts[0])
        self.assertIn('Stop macro', texts[1])

    def test_empty_launch_does_not_start_a_worker(self):
        with mock.patch('cellar.ui.launching.bg') as bg:
            self.w.start_launch([])
        bg.assert_not_called()
        self.assertFalse(self.w.launching)

    def test_live_refresh_updates_label_when_selected_client_stops(self):
        with mock.patch.object(self.w.launcher, 'alive_instances', return_value=[
                SimpleNamespace(account=self.accs[0], frozen=False, macro=None, screen=None)]):
            self.w.update_running()
        self.assertEqual(self.w.account_launch.text(), 'Relaunch')
        with mock.patch.object(self.w.launcher, 'alive_instances', return_value=[]):
            self.w.update_running()
        self.assertEqual(self.w.account_launch.text(), 'Launch')

    def test_screen_mode_save_offers_restart_without_interrupting_clients(self):
        for n, a in enumerate(self.accs):
            a.background = True
            self.w.launcher.instances.append(Instance(account=a, screen=object(),
                                                     spec=LaunchSpec(place_id=100 + n)))
        self.w.model.running = {a.id for a in self.accs}
        with mock.patch.object(store, 'save_accounts', return_value=True), \
                mock.patch.object(self.w, 'toast') as toast, \
                mock.patch.object(self.w, 'start_launch') as launch:
            self.w.set_screen_mode(self.accs, False)
            self.assertTrue(all(not a.background for a in self.accs))
            launch.assert_not_called()
            label, callback = toast.call_args.kwargs['action']
            self.assertEqual(label, 'Restart now')
            callback()
        args, kwargs = launch.call_args
        self.assertEqual(args[0], self.accs)
        self.assertFalse(kwargs['allow_saved'])
        self.assertEqual([kwargs['targets'][a.id].place_id for a in self.accs], [100, 101])

    def test_screen_mode_save_failure_restores_each_accounts_previous_choice(self):
        self.accs[0].background = True
        with mock.patch.object(store, 'save_accounts', return_value=False), \
                mock.patch.object(accounts, 'warn') as warn, mock.patch.object(self.w, 'toast') as toast:
            self.w.set_screen_mode(self.accs, False)
        self.assertEqual([a.background for a in self.accs], [True, False])
        warn.assert_called_once()
        toast.assert_not_called()

    def test_screen_mode_pending_excludes_offline_matching_and_stopped_clients(self):
        a, b = self.accs
        a.background = b.background = True
        i = Instance(account=a, screen=None, spec=LaunchSpec(place_id=100))
        self.w.launcher.instances = [i, Instance(account=b, screen=None)]
        self.w.model.running = {a.id}
        self.assertEqual(self.w.screen_mode_pending(self.accs), [i])
        i.user_closed = True
        self.assertEqual(self.w.screen_mode_pending(self.accs), [])
        i.user_closed, i.screen = False, object()
        self.assertEqual(self.w.screen_mode_pending(self.accs), [])

    def test_screen_mode_menu_shows_mixed_saved_values_and_restart_action(self):
        self.accs[0].background = True
        self.w.select_accounts(self.accs)
        with mock.patch.object(accounts, 'popup') as popup:
            self.w.context_menu(QPoint())
            menu = popup.call_args.args[0]
            sm = next(a.menu() for a in menu.actions() if a.text() == 'Screen mode')
            self.assertEqual([a.isChecked() for a in sm.actions() if a.isCheckable()], [False, False])
            self.assertFalse(sm.actions()[-1].isEnabled())
            menu.deleteLater()

    def test_screen_mode_menu_actions_choose_the_named_mode(self):
        with mock.patch.object(accounts, 'popup') as popup, \
                mock.patch.object(self.w, 'set_screen_mode') as choose:
            self.w.context_menu(QPoint())
            menu = popup.call_args.args[0]
            sm = next(a.menu() for a in menu.actions() if a.text() == 'Screen mode')
            choices = [a for a in sm.actions() if a.isCheckable()]
            choices[0].trigger()
            self.assertIs(choose.call_args.args[1], False)
            choices[1].trigger()
            self.assertIs(choose.call_args.args[1], True)
            menu.deleteLater()

    def test_screen_mode_change_refuses_during_launch_and_without_multi_instance(self):
        with mock.patch.object(store, 'save_accounts') as save, mock.patch.object(self.w, 'toast'), \
                mock.patch.object(accounts, 'warn') as warn:
            self.w.launching = True
            self.w.set_screen_mode(self.accs, True)
            self.w.launching = False
            store.settings.multi_instance = False
            self.w.set_screen_mode(self.accs, True)
        save.assert_not_called()
        warn.assert_called_once()

    def test_retry_screen_mode_restart_keeps_failed_accounts_own_target(self):
        a, b = self.accs
        targets = {a.id: LaunchSpec(place_id=100), b.id: LaunchSpec(kind='Private', place_id=200, link_code='fake')}
        queue = self.w.launch_page.queue
        queue.start(self.accs, targets[a.id], False, targets=targets)
        queue.set(a, 'ok')
        queue.set(b, 'fail', 'test')
        queue.finish(False)
        with mock.patch.object(self.w, 'start_launch') as launch:
            queue._retry()
        self.assertEqual(launch.call_args.args[0], [b])
        self.assertEqual(set(launch.call_args.kwargs['targets']), {b.id})
        self.assertEqual(launch.call_args.kwargs['targets'][b.id].link_code, 'fake')

    def test_bulk_edit_offers_restart_only_after_saving_changed_mode(self):
        self.w.select_accounts(self.accs)
        for a in self.accs:
            a.background = True

        def edit(accs):
            for a in accs:
                a.background = False

        with mock.patch.object(accounts, 'BulkEditDialog') as dialog, \
                mock.patch.object(store, 'save_accounts', return_value=True), \
                mock.patch.object(self.w, 'offer_screen_mode_restart') as offer:
            dialog.return_value.exec.return_value = True
            dialog.return_value.apply.side_effect = edit
            self.w.edit_selected()
        offer.assert_called_once_with(self.accs)

    def test_bulk_edit_failed_save_does_not_offer_restart_or_keep_new_mode(self):
        self.w.select_accounts(self.accs)

        def edit(accs):
            for a in accs:
                a.background = True

        with mock.patch.object(accounts, 'BulkEditDialog') as dialog, \
                mock.patch.object(store, 'save_accounts', return_value=False), \
                mock.patch.object(accounts, 'warn'), \
                mock.patch.object(self.w, 'offer_screen_mode_restart') as offer:
            dialog.return_value.exec.return_value = True
            dialog.return_value.apply.side_effect = edit
            self.w.edit_selected()
        offer.assert_not_called()
        self.assertTrue(all(not a.background for a in self.accs))


class ActionNames(unittest.TestCase):
    def test_empty_selection_and_running_unselected_accounts(self):
        self.assertEqual(util.launch_action([], {'a'}), 'Launch')
        self.assertEqual(util.launch_action(['b'], {'a'}), 'Launch')
