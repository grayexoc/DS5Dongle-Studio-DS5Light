import unittest
from unittest.mock import Mock, patch
from studio_settings_protocol import SettingsClient, checked_save_profile, PartialApplyError, field_matches


class SaveTests(unittest.TestCase):
    def test_every_mask_bit_is_significant(self):
        c=SettingsClient(None)
        c.bulk=c.guarded_profile_save=True
        c.command=Mock(return_value=bytes([102,11,0,1]))
        profile=dict(index=0,config_token='000000001234abcd')
        c.profile=Mock(return_value=profile)
        baseline=dict(macro_disable=0xffffffff)
        c.read_fields=Mock(return_value=(baseline,[]))
        for bit in range(32):
            change=dict(macro_disable=0xffffffff ^ (1<<bit))
            with self.assertRaises(PartialApplyError):c.write_fields(change,baseline)
            with self.assertRaises(RuntimeError):checked_save_profile(c,profile,change)
        self.assertFalse(field_matches('lightbar_rgb',0xffffff,0xfffffe))
        self.assertTrue(field_matches('haptics_gain',1.20000005,1.2))
        self.assertFalse(field_matches('haptics_gain',1.21,1.2))


    def test_runtime_audio_conflicts(self):
        from studio_settings_protocol import baseline_matches
        base=dict(speaker_volume=12,headset_volume=21,speaker_gain=4,sync_spk_headset_volume=1,macro_disable=1)
        a,b='0100000012345678','0100000087654321'
        for key in ('speaker_volume','headset_volume','speaker_gain'):
            now=dict(base,**{key:7})
            self.assertTrue(baseline_matches(base,now,{'macro_disable':0},a,b))
            self.assertFalse(baseline_matches(base,now,{key:6},a,b))
            self.assertFalse(baseline_matches(base,dict(now,macro_disable=2),{},a,b))
            self.assertFalse(baseline_matches(base,now,{},a,'0200000087654321'))
            self.assertFalse(baseline_matches(base,now,{},a,None))
            del now[key]
            self.assertFalse(baseline_matches(base,now,{},a,b))
        self.assertFalse(baseline_matches(base,base,{},a,b))
        self.assertFalse(baseline_matches(base,dict(base,speaker_volume=1),{'headset_volume':5},a,b))

    def test_same_name_replacement_prevents_recommended_write(self):
        from test_studio_recommended import Client,Slot,save_and_activate
        c=Client()
        c.slot=Slot(2,'saved','Boss',8)
        c.stamp['catalog_revision']=8
        for revision in (None,7):
            with self.assertRaisesRegex(RuntimeError,'슬롯'):
                save_and_activate(c,dict(auto_haptics_enable=0),'New',2,('saved','Boss',revision),
                                  dict(c.stamp),dict(c.values),lambda _:None)
        self.assertEqual(c.calls,[])

    def test_guard_capability_requires_extended_profile(self):
        c=SettingsClient(None)
        raw=bytearray(64)
        raw[30:34]=b'REV1'
        raw[47:51]=b'SLT1'
        c.metadata=Mock(return_value=raw)
        self.assertNotIn('guarded_bulk',c.profile(include_revision=True))
        raw[55:59]=b'BWR1'
        self.assertTrue(c.profile(include_revision=True)['guarded_bulk'])
        self.assertNotIn('guarded_bulk',c.profile())

    def test_guard_bytes_and_old_firmware(self):
        c=SettingsClient(None)
        c._write_tags_confirmed=c.guarded_profile_save=True
        c.catalog_guard_supported=True
        c.command=Mock(return_value=bytes([102,8,0,4]))
        p=dict(index=1,config_token='1100000012345678',catalog_revision=0x12345678)
        c.save_slot(4,'test',expected_profile=p)
        payload=c.command.call_args.args[1]
        self.assertEqual(len(payload),61)
        self.assertEqual(payload[18:35],b'S1\x01'+bytes.fromhex(p['config_token'])+b'C1\x78\x56\x34\x12')
        c.catalog_guard_supported=False
        c.profile=Mock(return_value=dict(p,catalog_revision=5))
        with self.assertRaisesRegex(RuntimeError,'슬롯'):c.save_slot(4,'test',expected_profile=p)
        c.command.assert_called_once()
