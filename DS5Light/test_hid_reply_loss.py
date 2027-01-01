import unittest
from unittest.mock import Mock

from studio_settings_protocol import SettingsClient, PartialApplyError


class ReplyLoss(unittest.TestCase):
    def test_metadata_consumed_then_reissued(self):
        device = Mock()
        device.send_feature_report.return_value = 64
        def read(*_):
            if device.send_feature_report.call_count == 1:
                return bytes(64)
            return bytes([129, 102, 103, 0, 2, 0]).ljust(64, b'\0')
        device.get_feature_report.side_effect = read
        client = SettingsClient(device, sleep=lambda _: None)
        self.assertEqual(client.profile()['index'], 2)
        self.assertEqual(device.send_feature_report.call_count, 2)

    def test_guarded_lost_ack(self):
        key = 'auto_haptics_lowpass_hz'
        before = dict(index=1, config_token='ffffffff12345678', guarded_bulk=True)
        after = dict(before, config_token='0000000087654321')
        for label, first, last, actual, error, ok in [
            ('wrapped', after, after, 146, TimeoutError(), True),
            ('unchanged', before, before, 146, TimeoutError(), False),
            ('wrong slot', dict(after, index=2), after, 146, TimeoutError(), False),
            ('wrong value', after, after, 145, TimeoutError(), False),
            ('changed during check', after, before, 146, TimeoutError(), False),
            ('explicit rejection', after, after, 146, bytes([102,11,3,0]), False),
            ('cancelled', after, after, 146, RuntimeError(), False),
        ]:
            with self.subTest(label):
                client = SettingsClient(None)
                client.bulk = True
                client.command = Mock(side_effect=[error])
                client.profile = Mock(side_effect=[first, last])
                client.read_fields = Mock(return_value=({key:actual}, []))
                def write():
                    return client.write_fields({key:146}, {key:145}, expected_profile=before)
                if ok:
                    self.assertEqual(write(), {key:146})
                    self.assertEqual(client.profile.call_count, 2)
                else:
                    self.assertRaises(PartialApplyError, write)
                client.command.assert_called_once()

    def test_untagged_write_never_repeated(self):
        client = SettingsClient(None)
        client.bulk = True
        client.command = Mock(side_effect=TimeoutError())
        client.profile = Mock()
        self.assertRaises(PartialApplyError, client.write_fields,
                          {'auto_haptics_lowpass_hz':146}, {'auto_haptics_lowpass_hz':145})
        client.command.assert_called_once()
        client.profile.assert_not_called()
