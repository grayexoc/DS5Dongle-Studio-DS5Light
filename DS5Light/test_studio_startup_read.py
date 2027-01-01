"""Launch-time read regression. Simulated replies/clocks, no actual HID I/O."""
import time,unittest,struct
from types import SimpleNamespace as NS
from unittest.mock import patch,Mock
import test_studio_settings as fixture
from studio_backup import backup_all
from studio_fields import FIELDS
from studio_scope import EDITABLE,LIGHTBAR_FIELDS,OPTIONAL_FIELDS
from studio_settings_protocol import SettingsClient,encode
from studio_snapshot import snapshot, snapshot_error_text

class ReadTests(unittest.TestCase):
    def test_snapshot_stage_preserves_original_error_and_cancel(self):
        for method, ko, en in (
                ('identity', '설정 HID 열기 완료', 'Settings HID opened'),
                ('profile', '펌웨어 정보 조회 완료', 'Firmware query completed'),
                ('read_fields', '현재 프로필 조회 완료', 'Active profile read'),
                ('cancel', None, None)):
            with self.subTest(method=method):
                cancelled = []
                error = RuntimeError('cancelled') if method=='cancel' else TimeoutError('timeout')
                def fail(*args, **kwargs):
                    if method=='cancel':
                        cancelled.append(True)
                    raise error
                client = Mock()
                client.profile.return_value = dict(index=0)
                identity = Mock(return_value=('v57',22))
                target = identity if method=='identity' else client.profile if method=='cancel' else getattr(client,method)
                target.side_effect = fail
                with patch('studio_snapshot.devices',return_value=[dict(path=b'Pico')]), \
                     patch('studio_snapshot.identity_fields',identity), \
                     patch('studio_snapshot.SettingsClient',return_value=client),patch('hid.device'):
                    with self.assertRaises(type(error)) as raised:
                        snapshot(b'Pico',cancel=lambda:bool(cancelled))
                self.assertIs(raised.exception,error)
                for language,label in [('ko',ko),('en',en)]:
                    with patch('localization.LANGUAGE',language):
                        text=snapshot_error_text(error)
                        if label is None:
                            self.assertEqual(text,'cancelled')
                        else:
                            self.assertTrue(text.startswith(label), text)
                            self.assertTrue(text.endswith('timeout'), text)

    def test_negative_optional_probe_returns_once_without_waiting_for_success_echo(self):
        d=Mock();d.send_feature_report.return_value=64
        d.get_feature_report.return_value=b'\x81\x66\x0c\x01\x00'+bytes(59)
        sleeps=[];c=SettingsClient(d,sleep=sleeps.append)
        self.assertEqual(c.read_lightbar(),{})
        self.assertEqual(sleeps,[]);d.send_feature_report.assert_called_once()
        d.get_feature_report.assert_called_once_with(0x81,64)
    def test_failed_optional_probe_can_recover_on_same_client(self):
        for name,keys in (('read_lightbar',('lightbar_fixed','lightbar_rgb')),
                          ('read_rumble',('rumble_gain','rumble_release'))):
            for error in (TimeoutError,OSError):
                with self.subTest(probe=name,error=error):
                    d=fixture.Device();c=SettingsClient(d,sleep=lambda _:None)
                    probe=getattr(c,name)
                    fields=[FIELDS[key] for key in keys]
                    with patch.object(c,'command',side_effect=error):
                        with self.assertRaises(error):probe()
                        self.assertEqual(c.read_fields(fields),({},list(keys)))
                    expected={key:d.values[key] for key in keys}
                    self.assertEqual(probe(),expected)
                    self.assertEqual(c.read_fields(fields),(expected,[]))
    def test_negative_optional_probe_validates_supported_prefix(self):
        c=SettingsClient(None)
        with patch.object(c,'command',return_value=b'\x66\x0c\x01\x01\xc3\x01\x64'):
            self.assertEqual(c.read_rumble(),{})
        with patch.object(c,'command',return_value=b'\x66\x0c\x01\x01\xc1\x01\x00'):
            with self.assertRaises(ValueError):c.read_rumble(refresh=True)
    def test_backup_rechecks_optional_fields_and_stops_on_transport_failure(self):
        for failed_fid in (0xc1,0xc3):
            with self.subTest(failed_fid=failed_fid):
                c=SettingsClient(fixture.Device(),sleep=lambda _:None)
                c.read_lightbar();c.read_rumble()
                original=c.command
                def command(code,payload=b'',*args,**kwargs):
                    if code==12 and payload[:2]==bytes((2,failed_fid)):raise TimeoutError
                    return original(code,payload,*args,**kwargs)
                with patch.object(c,'command',side_effect=command),patch.object(c,'slots') as slots:
                    with self.assertRaises(TimeoutError):backup_all(c)
                    slots.assert_not_called()
    def test_one_unsupported_field_does_not_disable_later_bulk_groups(self):
        fields=[f for k,f in EDITABLE.items() if k not in OPTIONAL_FIELDS][:27]
        bad=fields[3][0]
        class Device(fixture.Device):
            def send_feature_report(self,p):
                if p[2]==12 and bad in p[4:4+p[3]]:
                    self.sent.append(p);body=bytearray([0x66,12,1,0])
                    for fid in p[4:4+p[3]]:
                        if fid==bad:break
                        field=next(f for f in FIELDS.values() if f[0]==fid)
                        data=encode(field,self.values[field[1]])
                        body.extend([fid,len(data)]);body.extend(data);body[3]+=1
                    self.reply=(b'\x81'+body).ljust(64,b'\0');return 64
                return super().send_feature_report(p)
        d=Device();c=SettingsClient(d,sleep=lambda _:None);c.bulk=True
        values,missing=c.read_fields(fields)
        self.assertEqual(set(values),{f[1] for f in fields if f[0]!=bad})
        self.assertEqual(missing,[fields[3][1]])
        self.assertEqual(sum(p[2]==12 and p[3]>1 for p in d.sent),3)
        self.assertEqual(sum(p[2]==4 for p in d.sent),9)
    def test_enumeration_and_lock_wait_do_not_consume_active_read_budget(self):
        import studio_snapshot as module
        clock=[0.];calls=[0]
        def now():return clock[0]
        def acquire(**kw):
            clock[0]+=.1;calls[0]+=1;return calls[0]>=20
        lock=NS(acquire=acquire,release=Mock())
        def rows():clock[0]+=2.;return [dict(path=b'fake')]
        class Client:
            def __init__(self,*args,**kw):self.deadline=None
            def profile(self,*,include_revision=False):return dict(index=0,name='Current',edited=False)
            def read_fields(self):
                clock[0]+=3.;self.check_cancel();return {'auto_haptics_enable':1},[]
            def standby_mode(self):return 0
            def controller_ready(self):return False
            def check_cancel(self):
                if clock[0]>=self.deadline:raise RuntimeError('read timeout')
        with patch.object(module.time,'monotonic',now),patch.object(module,'devices',side_effect=rows),patch.object(module,'_DEVICE_LOCK',lock),patch.object(module,'SettingsClient',Client),patch.object(module,'identity_fields',return_value=('v1.42.0',19)),patch('hid.device',return_value=Mock()):
            result=snapshot(b'fake')
        self.assertEqual(result['cfg'],19);self.assertIs(result['profile']['controller_ready'],False)
        lock.release.assert_called_once()

    def test_snapshot_rejects_changed_config_with_same_already_edited_profile(self):
        client=Mock()
        header=dict(index=3,name='Mix',edited=True,config_token='begin')
        client.profile.side_effect=[header,dict(header,config_token='end')]
        client.read_fields.return_value=({'auto_haptics_enable':1,'auto_haptics_gain':95},[])
        with patch('studio_snapshot.devices',return_value=[dict(path=b'Pico')]), \
             patch('studio_snapshot.identity_fields',return_value=('v47',22)), \
             patch('studio_snapshot.SettingsClient',return_value=client),patch('hid.device',return_value=Mock()):
            with self.assertRaisesRegex(RuntimeError,'조회 중'):snapshot(b'Pico')
        self.assertEqual([call.kwargs for call in client.profile.call_args_list],[dict(include_revision=True)]*2)

class EntryTests(unittest.TestCase):
    setUp=fixture.NativeUITests.setUp
    tearDown=fixture.NativeUITests.tearDown
    editor=fixture.NativeUITests.editor
    def finish(self,ui):
        end=time.monotonic()+3
        while ui.busy and time.monotonic()<end:self.root.update();time.sleep(.005)
        self.assertFalse(ui.busy)
    def test_failure_stops_auto_followups_until_explicit_retry(self):
        ui=self.editor();ui.entry_queries_enabled=True
        def fail():raise RuntimeError('simulated query timeout')
        ui.task('entry_read',fail);self.finish(ui)
        self.assertTrue(ui.entry_failed);self.assertIsNone(ui.entry_job)
        with patch.object(ui,'task') as task:
            ui.schedule_entry();ui.entry_step(ui.entry_generation);self.root.update_idletasks()
            task.assert_not_called()
        ui.task('read',lambda:dict(choose=True,rows=[]));self.finish(ui)
        self.assertFalse(ui.entry_failed)
    def test_missing_optional_fields_are_not_treated_as_unread_on_next_entry(self):
        ui=self.editor();ui.entry_queries_enabled=True;ui.category=0
        ui.unsupported_fields=set(LIGHTBAR_FIELDS)
        for key in LIGHTBAR_FIELDS:ui.doc.values.pop(key);ui.doc.baseline.pop(key)
        with patch.object(ui,'task') as task:
            ui.begin_entry();self.root.update_idletasks();task.assert_not_called()
    def test_open_settings_keeps_pending_lightweight_initial_probe(self):
        ui=self.editor();callback=Mock()
        self.ui.studio.startup_id=self.root.after(1,callback)
        job=self.ui.studio.startup_id
        ui.open();self.root.update_idletasks();callback.assert_not_called()
        self.assertEqual(self.ui.studio.startup_id,job)

if __name__=='__main__':unittest.main()
