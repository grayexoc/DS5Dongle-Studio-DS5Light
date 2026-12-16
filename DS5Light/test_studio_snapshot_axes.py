import math
import struct
import unittest
from unittest.mock import Mock, patch

from device_diagnostics import axis_summary, decode_status, speaker_reasons
from studio_macro_design import MacroDraft
from studio_macro_tools import LiveMonitor
from studio_settings_protocol import SettingsClient


class SnapshotTests(unittest.TestCase):
    def test_new_firmware_single_read(self):
        client=Mock()
        client.macro_features.return_value=bytes(9)+bytes([63])
        reply=bytearray(63)
        reply[:5]=bytes([102,30,0,1,6])
        struct.pack_into('<HBHHHHBHBIB',reply,9,900,2,1,2,3,4,7,1025,3,1<<31,32)
        client.command.return_value=bytes(reply)
        device=Mock()
        device.read.return_value=[]
        monitor=LiveMonitor(b'test')
        monitor.stop=Mock()
        monitor.stop.wait.side_effect=[False,True]
        monitor.stop.is_set.return_value=False
        with patch('hid.device',return_value=device),patch('studio_macro_tools.SettingsClient',return_value=client):
            monitor.run()
        diag=monitor.results.get_nowait()['diag']
        self.assertEqual((diag['layer_flags'],diag['held_rows'],diag['last_action']),(3,1<<31,32))
        self.assertEqual((diag['keyboard'],diag['inject_high']),(1025,4))
        client.command.assert_called_once()
        client.read_one.assert_not_called()

    def test_gyro_outputs(self):
        client=SettingsClient(Mock())
        client._macro_extensions=True
        for code in (33,34,35):
            record=[1]+[0]*34
            record[17]=code
            draft=MacroDraft(record)
            self.assertEqual(draft.initial['output_kind'],'mouse')
            self.assertEqual(draft.build(draft.initial)[17],code)
            client._macro_feature_bits=31
            with self.assertRaises(RuntimeError):client.require_macro_features([record])
            client._macro_feature_bits=63
            client.require_macro_features([record])
            record[4]=32
            with self.assertRaises(ValueError):client.require_macro_features([record])

    def test_axes(self):
        samples=[(.5,[127]*4+[0,0])]*30+[(11.5,[128]*4+[0,0])]*30
        self.assertFalse(axis_summary(samples))
        for i in range(360):
            a=math.radians(i)
            samples.append((4,[round(127.5+127*math.cos(a)),round(127.5+127*math.sin(a)),128,128,255,192]))
        result=axis_summary(samples)
        self.assertEqual(result['L2'],[0,255])
        self.assertEqual(result['R2'],[0,192])
        self.assertLess(result['L']['radial_error'],1.)
        self.assertIsNone(result['R']['radial_error'])
        self.assertEqual(result['L']['jitter'],0)

    def test_mute_flags_legacy_unknown(self):
        data=bytearray(63)
        data[:5]=bytes([102,30,0,1,0])
        data[57:59]=bytes([1,2])
        self.assertNotIn('host_muted',decode_status(data))
        data[9]=224
        status=decode_status(data)
        self.assertEqual(len(speaker_reasons(status,dict(disable_speaker=True,headset_volume=0))),4)
