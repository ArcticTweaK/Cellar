"""Bulk screen choices must distinguish 'leave unchanged' from an explicit desktop choice."""
import threading
import unittest
from types import SimpleNamespace
from unittest import mock

from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import QApplication

from cellar import store
from cellar.models import Account, AppSettings, LaunchSpec
from cellar.ui import dialogs, launching


class BulkScreenModes(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def dialog(self, modes):
        accs = [Account(username=f'fake{n}', background=on) for n, on in enumerate(modes)]
        d = dialogs.BulkEditDialog(None, accs)
        self.addCleanup(self.dispose, d)
        return d, accs

    def dispose(self, d):
        d.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)

    def test_keep_current_displays_uniform_or_mixed_state_and_changes_nothing(self):
        for modes, text in (([True, True], 'all background'), ([False, False], 'all desktop'),
                            ([True, False], '1 background, 1 desktop')):
            with self.subTest(modes=modes):
                d, accs = self.dialog(modes)
                self.assertIsNone(d.bg.currentData())
                self.assertIn(text, d.bg.currentText())
                d.apply(accs)
                self.assertEqual([a.background for a in accs], modes)

    def test_explicit_desktop_and_background_apply_to_every_selected_account(self):
        for target in (False, True):
            with self.subTest(target=target):
                d, accs = self.dialog([True, False])
                accs[0].group = 'keep this'
                d.bg.setCurrentIndex(d.bg.findData(target))
                d.apply(accs)
                self.assertEqual([a.background for a in accs], [target, target])
                self.assertEqual(accs[0].group, 'keep this')

    def test_quality_alt_settings_turns_full_quality_off_for_every_account(self):
        # the bug: "Alt settings" was already showing, so choosing it ticked nothing and OK changed nothing
        accs = [Account(username=f'fake{n}', full_quality=full) for n, full in enumerate((True, False, True))]
        d = dialogs.BulkEditDialog(None, accs)
        self.addCleanup(self.dispose, d)
        self.assertIsNone(d.full.currentData())
        self.assertIn('2 full quality, 1 alt settings', d.full.currentText())
        d.apply(accs)
        self.assertEqual([a.full_quality for a in accs], [True, False, True])     # Keep current: unchanged
        d.full.setCurrentIndex(d.full.findData(False))
        d.apply(accs)
        self.assertEqual([a.full_quality for a in accs], [False, False, False])

    def test_cancel_does_not_apply_screen_choice(self):
        d, accs = self.dialog([True, True])
        d.bg.setCurrentIndex(d.bg.findData(False))
        d.reject()
        self.assertEqual([a.background for a in accs], [True, True])


class ScreenRestartTargets(unittest.TestCase):
    def test_sequence_uses_each_accounts_target_instead_of_saved_game_or_launch_form(self):
        accs = [Account(username='one', saved_place_id='999'), Account(username='two', saved_place_id='888')]
        targets = {a.id: LaunchSpec(place_id=100 + n) for n, a in enumerate(accs)}
        mw = SimpleNamespace(launch_page=SimpleNamespace(queue=mock.Mock()), log=mock.Mock(),
                             launcher=SimpleNamespace(breaker_clear=mock.Mock(), launch=mock.Mock(return_value=True)),
                             add_recent=mock.Mock(), update_running=mock.Mock(), desktop_notify=mock.Mock())
        with mock.patch.object(store, 'settings', AppSettings(launch_delay_sec=0, use_saved_per_account=True)), \
                mock.patch.object(store, 'accounts', accs), \
                mock.patch.object(launching, 'ui', side_effect=lambda fn: fn()), \
                mock.patch.object(launching.specs, 'saved_spec') as saved:
            launching.LaunchMixin.run_sequence(mw, accs, LaunchSpec(place_id=777), True, threading.Event(),
                                               targets=targets)
        saved.assert_not_called()
        self.assertEqual([call.args[1].place_id for call in mw.launcher.launch.call_args_list], [100, 101])
        self.assertIsNot(mw.launcher.launch.call_args_list[0].args[1], targets[accs[0].id])
