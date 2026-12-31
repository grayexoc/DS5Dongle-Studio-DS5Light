import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

import controller_presence as presence
import studio_slots as slots
import studio_startup as startup
import studio_snapshot as snapshot
from device_binding import DeviceBinding
from studio_document import SettingsDocument
from studio_entry import EntryQueries
from studio_panel import StudioPanel
from studio_settings_ui import StudioSettings


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.row = dict(path=b'vid_1209', serial_number='mine', vendor_id=0x1209, product_id=1,
                        usage_page=0xff00, usage=1, product_string=None, interface_number=2,
                        container_id='container', usb_parent_id='parent')
        self.binding = DeviceBinding()
        with patch('windows_device_identity.usb_port_paths', return_value=('port',)):
            self.binding.bind_hid(self.row)
        self.enterContext(patch.dict(slots._verified_xinput, clear=True))
        self.enterContext(patch('hid.enumerate', side_effect=lambda vid,pid: [self.row] if vid==0x1209 else []))
        self.enterContext(patch('hid.device'))
        self.features = self.enterContext(patch.object(slots,'studio_features',return_value={128,129,132}))
        self.client = self.enterContext(patch.object(slots,'StudioClient'))
        self.client.return_value.metadata.return_value=bytes(3)+b'v62'

    def test_route_ignores_endpoint_path_but_not_user_selection(self):
        from app import App
        app=Mock()
        app.scope.get.return_value='global'
        app.destination.get.return_value='Studio'
        app.endpoint_id='old'
        route=App._run_route(app)
        app.endpoint_id='new'
        self.assertEqual(route,App._run_route(app))
        app.destination.get.return_value='Other'
        self.assertNotEqual(route,App._run_route(app))

    def test_idle_probes_without_declaring_false_disconnect(self):
        with patch.object(presence,'start_thread',side_effect=lambda th:th.run()):
            idle=presence.IdleControllerPresence()
            idle.arm()
            idle.next_check=0
            idle.tick(self.binding,True)
            self.assertIs(idle.tick(self.binding,True),True)
            self.assertFalse(idle.absent)
            self.client.return_value.metadata.assert_called_once_with(5)

    def test_idle_result_cannot_replace_new_selection(self):
        idle=presence.IdleControllerPresence()
        idle.arm()
        idle.next_check=0
        with patch.object(presence,'start_thread',side_effect=lambda th:th.run()), \
             patch('windows_device_identity.usb_port_paths',return_value=()):
            idle.tick(self.binding,True)
            self.binding.bind_hid(dict(self.row,path=b'new',serial_number='new',container_id='new',usb_parent_id='new'))
            self.assertIsNone(idle.tick(self.binding,True))
            self.assertEqual(self.binding.snapshot().hid_path,b'new')

    def test_busy_xbox_is_retryable_on_startup(self):
        with slots._DEVICE_LOCK, self.assertRaises(TimeoutError):
            startup.initial_profile(self.binding,lambda:False,time.monotonic()+2)
        self.client.assert_not_called()

    def test_missing_name_on_entry_and_refresh(self):
        e=Mock()
        EntryQueries.merge_entry_snapshot(e,dict(rows=[self.row],choose=True))
        labels=snapshot.device_labels([self.row],None,None)
        self.assertEqual(e.device_choice.configure.call_args.kwargs['values'],labels)
        self.assertTrue(labels[0].endswith('01'))

    def test_recovery_only_reads_ready_once(self):
        import studio_profile_watch as watch
        with patch.object(watch,'StudioClient') as client, patch('studio_settings_protocol.SettingsClient') as diag:
            client.return_value.profile.return_value=dict(index=1,edited=False,name='Mix',auto_haptics_enable=1)
            diag.return_value.controller_ready.return_value=False
            watch.read_current(self.binding.snapshot())
            diag.assert_not_called()
            result=watch.read_current(self.binding.snapshot(),check_ready=True)
            self.assertIs(result['profile']['controller_ready'],False)
            diag.return_value.controller_ready.assert_called_once()

    def test_unreadable_xbox_with_other_pad_is_not_absence(self):
        other=dict(path=b'other',product_id=3302,usage_page=1,usage=5,serial_number='different')
        self.features.return_value=None
        with patch('hid.enumerate',side_effect=[[other],[self.row]]), self.assertRaises(TimeoutError):
            startup.initial_profile(self.binding,lambda:False,time.monotonic()+2)

    def test_same_path_recovery_clears_old_disconnect(self):
        p=StudioPanel.__new__(StudioPanel)
        p.app=NS(engine=None,_stop_message=None,status=Mock())
        p.app.status.get.return_value=''
        p.device_serials={}
        p.binding=Mock()
        p.profile_path=b'ours'
        p.observed_profile=None
        p.mark_pico_absent()
        profile=dict(index=1,edited=False,name='Mix',auto_haptics_enable=1)
        p._observe_profile(p.profile_path,profile)
        self.assertIsNone(p.controller_connected)
        p._observe_profile(p.profile_path,dict(profile,controller_ready=True))
        self.assertIs(p.controller_connected,True)

    def test_old_draft_cannot_suppress_discard_warning(self):
        e=StudioSettings.__new__(StudioSettings)
        e.doc=SettingsDocument()
        e.doc.load({'speaker_volume':30})
        e.doc.values['speaker_volume']=60
        e.failed_draft=(('old',1,'A'),{'speaker_volume':30},{'speaker_volume':55})
        e.busy=e.external_stale=False
        e.path=self.row['path']
        e.app=Mock()
        e.task=Mock()
        e.parent=None
        e.profile_stamp=dict(index=1,name='A')
        e.device_rows=[self.row]
        with patch('studio_settings_ui.messagebox.askyesno',return_value=False) as prompt:
            e.read()
            self.row['serial_number']='old'
            e.read()
            self.assertEqual(prompt.call_count,2)
        e.task.assert_not_called()
        self.assertEqual(e.doc.values['speaker_volume'],60)

    def test_fallback_survives_portable_folder_becoming_writable(self):
        from portable_settings import choose_path
        with TemporaryDirectory() as tmp:
            path=Path(tmp)/'preferences.json'
            path.write_text('{}')
            with patch('portable_settings.writable',return_value=False):
                fallback=choose_path(path,tmp,lambda:True)
            fallback.write_text('{"updated":true}')
            self.assertEqual(choose_path(path,tmp,lambda:self.fail()),fallback)

    def test_snapshot_retries_late_xbox_without_losing_lock(self):
        with patch('hid.enumerate',side_effect=[[],[],[],[self.row]]), \
             patch.object(snapshot,'identity_fields',return_value=('v62',22)), patch.object(snapshot,'SettingsClient') as client:
            client.return_value.profile.side_effect=RuntimeError('reached verified device')
            with self.assertRaisesRegex(RuntimeError,'reached verified device'):
                snapshot.snapshot(self.row['path'],binding=self.binding)
        self.assertFalse(slots._DEVICE_LOCK.locked())
