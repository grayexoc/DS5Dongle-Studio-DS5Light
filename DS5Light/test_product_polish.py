import unittest
from types import SimpleNamespace as NS
from unittest.mock import Mock,patch


class ProductTests(unittest.TestCase):
    def test_slider_updates_only_changed_labels(self):
        from app import App
        view = NS(engine=None, filter_on=Mock(), gain_slider=NS(enabled=True),
                  gain=Mock(), strength=Mock(), impact=Mock(), value_label=Mock(),
                  impact_label=Mock(), gain_limit=Mock(), gain_value=Mock())
        for field, value in [('filter_on', True), ('strength', 40), ('impact', 90), ('gain', 100)]:
            getattr(view, field).get.return_value = value
        App._render_slider_values(view)
        App._render_slider_values(view)
        view.strength.get.return_value = 55
        App._render_slider_values(view)
        self.assertEqual(view.value_label.configure.call_count, 2)
        self.assertEqual(view.impact_label.configure.call_count, 1)
        view.filter_on.get.return_value = False
        view.gain.get.return_value = 300
        view.gain_slider.enabled = False
        App._render_slider_values(view)
        self.assertEqual(view.impact_label.configure.call_count, 2)
        self.assertEqual(view.gain_limit.configure.call_count, 2)
        self.assertEqual(view.gain_value.configure.call_count, 1)

    def test_recovery_never_writes_to_another_device(self):
        from studio_settings_ui import StudioSettings
        editor=StudioSettings.__new__(StudioSettings)
        editor.parent=None
        editor.write_ready=True
        editor.progress=Mock()
        editor.path=b'p'
        editor.device_rows=[dict(path=b'p',serial_number='new')]
        editor.profile_stamp=dict(index=1,name='A')
        editor.failed_draft=(('old',1,'A'),{'speaker_volume':30},{'speaker_volume':55})
        editor.doc=NS(values={'speaker_volume':30},baseline={'speaker_volume':30},user_changes={})
        with patch('studio_settings_ui.messagebox.askyesno',return_value=True) as prompt:
            editor._recover_draft()
            prompt.assert_not_called()
            self.assertEqual(editor.doc.values['speaker_volume'],30)
            editor.device_rows[0]['serial_number']='old'
            editor._recover_draft()
            prompt.assert_called_once()
            self.assertEqual(editor.doc.values['speaker_volume'],55)
            self.assertIsNone(editor.failed_draft)

    def test_diagnostic_privacy(self):
        from product_status import redact
        sample={'profile':{'name':'private','index':3},'input':{'last_report_hex':'0102'},
                'samples':[{'serial':'secret','reports':42}],'error':r'C:\Users\player\audio.wav'}
        safe=redact(sample)
        self.assertEqual(safe['samples'],[{'reports':42}])
        self.assertEqual(safe['profile'],{'index':3})
        self.assertNotIn('player',str(safe))
        self.assertNotIn('0102',str(safe))
        self.assertEqual(sample['profile']['name'],'private')

    def test_build_marker(self):
        from app_version import firmware_build
        self.assertEqual(firmware_build(bytes(64)),'')
        self.assertEqual(firmware_build(bytes(33)+b'ID1abc-dirty'+bytes(19)),'abc-dirty')

    def test_connection_and_gain(self):
        from product_status import connection,output
        a=NS(studio=NS(profile_path=None,controller_connected=None),engine=None,profile_watch=NS(failures=0))
        self.assertEqual(connection(a),'pico')
        a.studio.profile_path=b'A'
        a.studio.controller_connected=False
        self.assertEqual(connection(a),'pad')
        a.studio.controller_connected=True
        a.engine=NS(phase='waiting')
        self.assertEqual(connection(a),'audio')
        a.engine=NS(phase='running',studio_live=False,controls=NS(gain=3,bypass=False),allow_shared_gain=False)
        self.assertEqual(output(a.engine),(1,True,True))
        a.engine.studio_live=True
        self.assertEqual(output(a.engine),(3,False,True))
        a.profile_watch.failures=2
        self.assertEqual(connection(a),'retry')

    def test_read_only_fallback_requires_choice(self):
        from portable_settings import choose_path
        from pathlib import Path
        from tempfile import TemporaryDirectory
        with TemporaryDirectory() as tmp:
            local=Path(tmp)/'portable'/'preferences.json'
            local.parent.mkdir()
            local.write_text('{"keep":1}')
            dest=Path(tmp)/'user'
            with patch('portable_settings.writable',return_value=False):
                self.assertEqual(choose_path(local,dest,lambda:False),local)
                other=choose_path(local,dest,lambda:True)
                self.assertNotEqual(other,local)
                self.assertEqual(other.read_bytes(),local.read_bytes())
                self.assertEqual(choose_path(local,dest,lambda:self.fail()),other)

    def test_close_cancel_before_device_stop(self):
        from app import make_close_handler
        e=NS(doc=NS(dirty=True,macros_pending_flash=False),invalid={})
        a=NS(root=Mock(),studio_settings=e,_closing=False,_close_requested=False,studio=Mock())
        with patch('app.messagebox.askyesno',return_value=False) as ask:
            make_close_handler(a,Mock())()
        ask.assert_called_once()
        self.assertFalse(a._close_requested)
        a.studio._cancel.set.assert_not_called()

    def test_restore_only_unchanged_fields(self):
        from studio_document import reconcile_draft
        old=dict(auto_haptics_gain=10,speaker_volume=20,headset_volume=30)
        wanted=dict(auto_haptics_gain=40,speaker_volume=50,headset_volume=60)
        current=dict(old,speaker_volume=50,headset_volume=70)
        restored,applied,conflicts=reconcile_draft(old,wanted,current)
        self.assertEqual(restored,{'auto_haptics_gain':40})
        self.assertEqual(applied,{'speaker_volume'})
        self.assertEqual(conflicts,{'headset_volume'})
