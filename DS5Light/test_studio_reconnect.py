"""Macro reboot recovery: reads may retry; save/reset must never repeat."""
import copy,threading,unittest
from types import SimpleNamespace
from unittest.mock import Mock,patch
import studio_reconnect as recovery
import test_studio_settings as fixture
from test_studio_macro_flow import record

PROFILE=dict(index=0,name='Mix',edited=False)
ROW=dict(path=b'new',serial_number='ours',product_string='DualSense')
def fresh(macros=None):
    return dict(rows=[ROW],path=b'new',cfg=19,version='v1.42.0',unsupported=[],
                values=fixture.defaults(),profile=dict(PROFILE,auto_haptics_enable=1),
                macros=macros or {'0':record(chord=1,keys=[4])})

class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.clock=0.;self.cancelled=False;self.waits=[]
        def wait(delay):self.waits.append(delay);self.clock+=delay;return self.cancelled
        self.cancel=SimpleNamespace(wait=wait,is_set=lambda:self.cancelled)
    def test_reenumeration_matches_serial_and_reads_macros(self):
        client=Mock();client.profile.return_value=PROFILE;client.read_macros.return_value=fresh()['macros']
        with patch.object(recovery.time,'monotonic',lambda:self.clock),patch.object(recovery,'devices',side_effect=[[],[dict(path=b'other',serial_number='other')],[ROW]]),patch.object(recovery,'snapshot',return_value=fresh()) as snapshot,patch('hid.device',return_value=Mock()),patch.object(recovery,'SettingsClient',return_value=client):
            result=recovery.wait_for_macros(b'old','ours',self.cancel)
        self.assertEqual(result['path'],b'new');self.assertEqual(len(self.waits),3)
        snapshot.assert_called_once();self.assertEqual(snapshot.call_args.kwargs['deadline'],30);client.read_macros.assert_called_once()
        client.write_fields.assert_not_called();client.save_flash.assert_not_called();client.reconnect_usb.assert_not_called()
    def test_v62_reconnect_with_bulk_capability(self):
        header=dict(PROFILE,config_token='0011223344556677',catalog_revision=7,guarded_bulk=True)
        result=fresh()
        result['profile'].update(header)
        result['values']['usb_gamepad_mode']=1
        row=dict(ROW,vendor_id=0x1209,product_id=1)
        binding=Mock()
        binding.resolve_hid.side_effect=lambda rows:next(iter(rows),None)
        client=Mock()
        client.profile.return_value=header
        with patch.object(recovery.time,'monotonic',lambda:self.clock),patch.object(recovery,'devices',return_value=[row]),patch.object(recovery,'snapshot',return_value=result),patch('hid.device'),patch.object(recovery,'SettingsClient',return_value=client):
            actual=recovery.wait_for_macros(b'old','ours',self.cancel,timeout=4,usb_mode_binding=binding,usb_mode=1)
        self.assertIs(actual,result)
        self.assertEqual(self.waits,[.8])
        client.read_macros.assert_called_once()
        client.reconnect_usb.assert_not_called()

    def test_catalog_revision_is_checked_against_snapshot(self):
        initial=dict(PROFILE,config_token='1234',catalog_revision=7)
        changed=dict(initial,catalog_revision=8)
        client=Mock()
        client.profile.side_effect=[changed,changed,changed,changed]
        first=fresh();first['profile'].update(initial)
        second=fresh();second['profile'].update(changed)
        with patch.object(recovery.time,'monotonic',lambda:self.clock),patch.object(recovery,'devices',return_value=[ROW]),patch.object(recovery,'snapshot',side_effect=[first,second]),patch('hid.device'),patch.object(recovery,'SettingsClient',return_value=client):
            result=recovery.wait_for_macros(b'old','ours',self.cancel,timeout=4)
        self.assertIs(result,second)
        self.assertEqual(client.read_macros.call_count,2)

    def test_wrong_or_ambiguous_device_never_opened_and_wait_is_bounded(self):
        for rows in ([dict(path=b'other',serial_number='other')],[ROW,dict(ROW,path=b'duplicate')]):
            self.clock=0.
            with patch.object(recovery.time,'monotonic',lambda:self.clock),patch.object(recovery,'devices',return_value=rows),patch.object(recovery,'snapshot') as snapshot:
                with self.assertRaises(TimeoutError):recovery.wait_for_macros(b'old','ours',self.cancel,timeout=5)
                snapshot.assert_not_called()
            self.assertLessEqual(self.clock,5)
    def test_cancel_does_not_query(self):
        self.cancelled=True
        with patch.object(recovery,'devices') as query:
            with self.assertRaisesRegex(RuntimeError,'취소'):recovery.wait_for_macros(b'old','ours',self.cancel)
            query.assert_not_called()

    def test_recovery_uses_captured_binding_when_hid_path_changes(self):
        from studio_reconnect import capture_reconnect_binding
        old=dict(ROW,path=b'old',serial_number=None,usb_parent_id='same-pico',vendor_id=0x054c)
        new=dict(old,path=b'new')
        client=Mock();client.profile.return_value=PROFILE
        with patch('windows_device_identity.hid_container',return_value=None),patch('windows_device_identity.usb_port_paths',return_value=()):
            binding=capture_reconnect_binding([old],b'old')
            with patch.object(recovery.time,'monotonic',lambda:self.clock),patch.object(recovery,'devices',return_value=[new]),patch.object(recovery,'snapshot',return_value=fresh()),patch('hid.device',return_value=Mock()),patch.object(recovery,'SettingsClient',return_value=client):
                read=Mock(return_value='verified')
                self.assertEqual(recovery.wait_for_macros(b'old',None,self.cancel,device_binding=binding,recovery_read=read)['recovery'],'verified')
                read.assert_called_once()
                client.save_slot.assert_not_called()
    def test_changed_profile_cannot_be_used_for_refreshed_table(self):
        client=Mock();client.profile.return_value=dict(PROFILE,index=1);client.read_macros.return_value={}
        with patch.object(recovery.time,'monotonic',lambda:self.clock),patch.object(recovery,'devices',return_value=[ROW]),patch.object(recovery,'snapshot',return_value=fresh()),patch('hid.device',return_value=Mock()),patch.object(recovery,'SettingsClient',return_value=client):
            with self.assertRaises(TimeoutError):recovery.wait_for_macros(b'old','ours',self.cancel,timeout=3)

    def test_interrupted_restore_checks_flash_and_live_values_without_writes(self):
        from studio_backup import RestoreInterrupted
        from studio_slots import Slot
        client=Mock()
        client.info.return_value=Slot(2,'saved','Mix')
        client.read_one.return_value=55
        interrupted=RestoreInterrupted('lost connection',{'inactive_time':5},(2,'Mix',{'inactive_time':55}))
        status=interrupted.read_recovery(client,{'values':{'inactive_time':55}})
        self.assertIn('실시간 설정 불일치',status)
        self.assertIn('중단된 슬롯 저장값 일치',status)
        client.read_one.assert_called_once()
        client.write_fields.assert_not_called()
        client.save_slot.assert_not_called()

class RecoveryUITests(unittest.TestCase):
    setUp=fixture.NativeUITests.setUp
    tearDown=fixture.NativeUITests.tearDown
    editor=fixture.NativeUITests.editor
    def poll(self,e):
        if e.poll_id:
            e.parent.after_cancel(e.poll_id);e.poll_id=None
        e.poll()
    def prepare(self,pending=False):
        refresh=patch.object(self.ui,'refresh_devices');refresh.start();self.addCleanup(refresh.stop)
        e=self.editor();e.path=b'old';e.device_rows=[dict(ROW,path=b'old')];e.profile_stamp=PROFILE
        old={'0':record(chord=1,keys=[4],label='Old')};new={'0':record(chord=1,keys=[4],label='New')}
        e.doc.macros=copy.deepcopy(old if pending else new);e.doc.macro_baseline=copy.deepcopy(old);e.doc.macros_pending_flash=pending
        table=copy.deepcopy(old);c=Mock();c.profile.return_value=PROFILE
        c.read_fields.return_value=(dict(e.doc.baseline),[]);c.write_fields.side_effect=lambda changes,current:changes
        c.read_macros.side_effect=lambda:copy.deepcopy(table)
        c.write_macro.side_effect=lambda index,data:table.update({str(index):list(data)})
        c.save_slot.side_effect=lambda index,name:setattr(c.profile,'return_value',dict(index=index,name=name,edited=False))
        return e,c,new
    def transaction(self,e,c,result,persist=False,shared=False):
        operations=[]
        with patch.object(e,'stopped_task',side_effect=lambda kind,op:operations.append(op)):
            if shared:e.save_shared_macros()
            else:e.apply(persist)
        with patch.object(e,'with_client',side_effect=lambda op:op(c)),patch.object(recovery,'wait_for_macros',return_value=result) as refresh:
            answer=operations[0]()
        return answer,refresh
    def finish(self,e,kind,answer,error=None):
        e.results.put((kind,answer,error))
        while not e.results.empty():self.poll(e)
    def test_profile_apply_and_save_preserve_pending_shared_definition_edits(self):
        e,c,new=self.prepare();e.changed('auto_haptics_gain',100)
        answer,refresh=self.transaction(e,c,fresh(),False)
        c.write_macro.assert_not_called();c.commit_macros.assert_not_called();c.save_flash.assert_not_called()
        refresh.assert_not_called();self.finish(e,'apply',answer)
        self.assertEqual(e.doc.macros,new);self.assertTrue(e.doc.macro_changes);self.assertTrue(e.doc.unsaved)
        c.reset_mock();c.read_fields.return_value=(dict(e.doc.baseline),[]);c.profile.return_value=e.profile_stamp
        reloaded=fresh();reloaded['values'].update(e.doc.baseline)
        answer,refresh=self.transaction(e,c,reloaded,True)
        c.write_macro.assert_not_called();c.commit_macros.assert_not_called();c.save_flash.assert_called_once();c.save_slot.assert_called_once()
        refresh.assert_called_once();self.finish(e,'apply',answer)
        self.assertTrue(e.doc.macro_changes);self.assertEqual(e.doc.macros,new);self.assertFalse(e.doc.unsaved)

    def test_register_and_activate_one_reconnect(self):
        e,c,new=self.prepare()
        empty={'0':[0]*35}
        e.doc.macro_baseline=empty
        c.read_macros.side_effect=[empty,new]
        e.doc.baseline['macro_disable']=e.doc.values['macro_disable']=0xffffffff
        c.read_fields.return_value=(dict(e.doc.baseline),[])
        verified=fresh(new)
        verified['values'].update(e.doc.baseline,macro_disable=0xfffffffe)
        with patch.object(e,'stopped_task') as task:
            e.save_registered_macro(0,new['0'],PROFILE,auto_activate=True)
        with patch.object(e,'with_client',side_effect=lambda op:op(c)),patch.object(recovery,'wait_for_macros',return_value=verified) as readback:
            answer=task.call_args.args[1]()
        c.commit_macros.assert_called_once();c.save_slot.assert_called_once_with(0,'Mix')
        c.save_flash.assert_called_once();c.reconnect_usb.assert_called_once();readback.assert_called_once()
        self.finish(e,'apply',answer)
        self.root.update_idletasks()
        self.assertTrue(e.write_ready);self.assertFalse(e.doc.macro_changes)
        self.assertEqual(e.doc.values['macro_disable'],0xfffffffe)

    def test_registration_stops_if_profile_changes_after_shared_commit(self):
        e,c,new=self.prepare()
        empty={'0':[0]*35}
        e.doc.macro_baseline=empty
        c.read_macros.side_effect=[empty,new]
        c.profile.side_effect=[PROFILE,dict(PROFILE,index=1)]
        with patch.object(e,'stopped_task') as task:
            e.save_registered_macro(0,new['0'],PROFILE,auto_activate=True)
        with patch.object(e,'with_client',side_effect=lambda op:op(c)):
            with self.assertRaisesRegex(RuntimeError,'공유 매핑 저장 확인'):
                task.call_args.args[1]()
        c.commit_macros.assert_called_once();c.write_fields.assert_not_called()
        c.save_slot.assert_not_called();c.reconnect_usb.assert_not_called()
    def test_trigger_edits_are_sent_again_after_temporary_apply(self):
        e,c,_=self.prepare()
        for strength in (25,90):
            e.changed('at_l2_strength',strength)
            c.read_fields.return_value=(dict(e.doc.baseline),[])
            result,_=self.transaction(e,c,fresh())
            self.assertTrue(result['trigger_changed'])
            self.assertEqual(c.write_fields.call_args.args[0],{'at_l2_strength':strength})
            self.finish(e,'apply',result)
            self.assertEqual(e.doc.baseline['at_l2_strength'],strength)
        c.save_flash.assert_not_called()

    def test_settings_edit_during_preflight_stops_before_any_setting_write(self):
        e,c,_=self.prepare();e.changed('auto_haptics_gain',100)
        c.profile.side_effect=[dict(PROFILE,config_token='begin'),dict(PROFILE,config_token='end')]
        with self.assertRaisesRegex(RuntimeError,'외부에서 설정이 변경'):
            self.transaction(e,c,fresh(),True)
        c.write_fields.assert_not_called();c.save_slot.assert_not_called();c.save_flash.assert_not_called()
        self.assertTrue(e.doc.dirty)

    def test_settings_apply_requires_the_read_revision_and_updates_it_after_success(self):
        e, c, _ = self.prepare()
        e.profile_revision = 'loaded'
        e.changed('auto_haptics_gain', 100)
        c.profile.return_value = dict(PROFILE, config_token='external')
        with self.assertRaisesRegex(RuntimeError, '외부에서 설정이 변경'):
            self.transaction(e, c, fresh())
        c.read_fields.assert_not_called()
        c.write_fields.assert_not_called()
        self.assertTrue(e.doc.dirty)

        loaded = dict(PROFILE, config_token='loaded')
        applied = dict(PROFILE, config_token='applied', edited=True)
        c.profile.side_effect = [loaded, loaded, applied]
        result, _ = self.transaction(e, c, fresh())
        self.finish(e, 'apply', result)
        self.assertEqual(e.profile_revision, 'applied')
        self.assertEqual(e.profile_stamp, dict(PROFILE, edited=True))
        c.save_slot.assert_not_called()
        c.save_flash.assert_not_called()
    def test_enabling_existing_macro_refreshes_after_interface_reconnect(self):
        e,c,_=self.prepare(pending=True);e.doc.macros_pending_flash=False
        e.doc.values['macro_disable']=0xfffffffe
        reloaded=fresh(e.doc.macros);reloaded['values']['macro_disable']=0xfffffffe
        answer,refresh=self.transaction(e,c,reloaded,False)
        refresh.assert_called_once();c.write_macro.assert_not_called()
        c.commit_macros.assert_not_called();c.save_flash.assert_not_called()
        self.assertTrue(answer['reconnect'])

    def test_uncertain_flash_save_is_not_repeated_or_reported_as_persistent_success(self):
        e,c,new=self.prepare();c.save_flash.side_effect=OSError('reply lost')
        answer,refresh=self.transaction(e,c,fresh(new),True)
        c.save_flash.assert_called_once();c.commit_macros.assert_not_called();c.save_slot.assert_called_once();c.reconnect_usb.assert_not_called()
        self.assertFalse(answer['saved']);self.assertTrue(answer['save_uncertain']);refresh.assert_called_once()
        self.finish(e,'apply',answer)
        self.assertTrue(e.uncertain);self.assertFalse(e.write_ready);self.assertFalse(e.doc.save_requested)
        self.assertTrue(e.doc.macro_changes)

    def test_catalog_conflict_stops_active_save_before_any_writes(self):
        e,c,_=self.prepare()
        e.profile_catalog_revision=10
        c.profile.return_value=dict(PROFILE,catalog_revision=11)
        with self.assertRaisesRegex(RuntimeError,'슬롯'):
            self.transaction(e,c,fresh(),True)
        c.write_fields.assert_not_called()
        c.save_slot.assert_not_called()

    def test_host_volume_change_does_not_overwrite_or_block_unrelated_save(self):
        e,c,_=self.prepare()
        e.profile_revision='0100000012345678'
        e.changed('auto_haptics_gain',100)
        c.profile.return_value=dict(PROFILE,config_token='0100000087654321')
        c.read_fields.return_value=(dict(e.doc.baseline,speaker_volume=42),[])
        e.doc.baseline['speaker_volume']=e.doc.values['speaker_volume']=20
        reloaded=fresh()
        reloaded['values'].update(auto_haptics_gain=100,speaker_volume=42)
        self.transaction(e,c,reloaded,True)
        changes,current=c.write_fields.call_args.args
        self.assertNotIn('speaker_volume',changes)
        self.assertEqual(current['speaker_volume'],42)
        c.save_slot.assert_called_once()

    def test_guarded_boot_save_keeps_slot_token_and_reports_conflict_without_a_retry(self):
        e,c,_=self.prepare();e.changed('auto_haptics_gain',100)
        c.guarded_profile_save=True
        loaded=dict(PROFILE,config_token='0000000000000001')
        applied=dict(loaded,edited=True,config_token='0000000000000002')
        saved=dict(applied,edited=False)
        c.profile.side_effect=[loaded,loaded,applied,applied,saved]
        c.read_fields.side_effect=[(dict(e.doc.baseline),[]),(dict(e.doc.baseline,auto_haptics_gain=100),[])]
        c.save_slot.side_effect=None
        c.save_flash.side_effect=RuntimeError('profile changed')
        with self.assertRaisesRegex(RuntimeError,'프로필 슬롯 저장 확인.*profile changed'):
            self.transaction(e,c,fresh(),True)
        self.assertEqual(c.save_slot.call_args.kwargs['expected_profile'],applied)
        self.assertEqual(c.save_flash.call_args.kwargs['expected_profile']['config_token'],applied['config_token'])
        c.save_slot.assert_called_once();c.save_flash.assert_called_once()

    def test_reconnect_rejects_unverified_saved_settings_and_keeps_edits(self):
        e,c,new=self.prepare()
        e.changed('auto_haptics_gain',100)
        for mismatch in ('value','missing','profile','edited'):
            with self.subTest(mismatch=mismatch):
                c.profile.return_value=PROFILE
                reloaded=fresh(new)
                reloaded['values'].update(e.doc.baseline)
                reloaded['values']['auto_haptics_gain']=100
                if mismatch=='value':
                    reloaded['values']['auto_haptics_gain']=73
                elif mismatch=='missing':
                    del reloaded['values']['auto_haptics_gain']
                elif mismatch=='profile':
                    reloaded['profile']['index']=1
                else:
                    reloaded['profile']['edited']=True
                with self.assertRaises(RuntimeError):
                    self.transaction(e,c,reloaded,True)
        callback=Mock()
        e.after_profile_save=callback
        e.doc.save_requested=True
        e.resume=True
        with patch.object(self.ui,'start') as start:
            self.finish(e,'apply',None,'Reconnected settings were not verified.')
            self.root.update_idletasks()
            start.assert_not_called()
        callback.assert_not_called()
        self.assertTrue(e.uncertain)
        self.assertFalse(e.write_ready)
        self.assertFalse(e.doc.save_requested)
        self.assertEqual(e.doc.changes,{'auto_haptics_gain':100})

    def test_uncertain_macro_commit_never_repeats_commit_or_sends_dependent_save(self):
        e,c,new=self.prepare();c.commit_macros.side_effect=TimeoutError('commit response lost')
        with self.assertRaises(TimeoutError):self.transaction(e,c,fresh(new),shared=True)
        c.commit_macros.assert_called_once();c.save_flash.assert_not_called();c.save_slot.assert_not_called();c.reconnect_usb.assert_not_called()
        self.finish(e,'shared_save',None,'commit response lost')
        self.assertTrue(e.uncertain);self.assertFalse(e.write_ready);self.assertTrue(e.doc.macro_changes)

    def test_usb_disappearance_after_save_does_not_repeat_writes(self):
        e,c,new=self.prepare();c.reconnect_usb.side_effect=OSError('USB reset')
        answer,refresh=self.transaction(e,c,fresh(new),shared=True)
        c.save_flash.assert_not_called();c.save_slot.assert_not_called();c.commit_macros.assert_called_once();c.reconnect_usb.assert_called_once()
        self.assertIn('reloaded',answer);refresh.assert_called_once()
    def test_recovery_failure_does_not_resume_or_discard_verified_records(self):
        e,c,new=self.prepare();operations=[]
        with patch.object(e,'stopped_task',side_effect=lambda kind,op:operations.append(op)):e.save_shared_macros()
        with patch.object(e,'with_client',side_effect=lambda op:op(c)),patch.object(recovery,'wait_for_macros',side_effect=TimeoutError('retry manually')):
            answer=operations[0]()
        e.resume=True;self.finish(e,'shared_save',answer)
        self.assertFalse(e.resume);self.assertFalse(e.write_ready);self.assertTrue(e.uncertain)
        self.assertEqual(e.doc.macros,new);self.assertIn('확인',e.progress.cget('text'))
        c.save_flash.assert_not_called();c.commit_macros.assert_called_once()
    def test_shared_hidden_serial_retains_parent_for_readback(self):
        e,c,new=self.prepare()
        old=dict(e.device_rows[0],serial_number=None,container_id='old',usb_parent_id='same')
        e.device_rows=[old]
        changed=dict(old,path=b'new',container_id='new')
        with patch('windows_device_identity.usb_port_paths',return_value=()):
            _,refresh=self.transaction(e,c,fresh(),shared=True)
        binding=refresh.call_args.kwargs.get('device_binding')
        self.assertIsNotNone(binding)
        self.assertEqual(binding.resolve_hid([changed],allow_mode_change=False),changed)
        self.assertIsNone(binding.resolve_hid([dict(changed,usb_parent_id='foreign')],allow_mode_change=False))

    def test_shared_reconnect_same_serial_keeps_local_profile_draft_writable(self):
        e,c,new=self.prepare();e.changed('auto_haptics_gain',100)
        e.profile_revision = 'loaded'
        reloaded = fresh(new)
        reloaded['profile']['config_token'] = 'reconnected'
        answer,_=self.transaction(e,c,reloaded,shared=True)
        self.finish(e,'shared_save',answer)
        self.assertEqual(e.doc.changes,{'auto_haptics_gain':100})
        self.assertTrue(e.write_ready);self.assertFalse(e.uncertain)
        self.assertEqual(e.profile_revision, 'reconnected')

    def test_shared_reconnect_does_not_rebase_a_draft_when_scalar_readback_changed(self):
        e,c,new=self.prepare();e.changed('auto_haptics_gain',100)
        e.profile_revision = 'loaded'
        reloaded = fresh(new)
        reloaded['profile']['config_token'] = 'reconnected'
        reloaded['values']['auto_haptics_gain'] = 90
        answer,_=self.transaction(e,c,reloaded,shared=True)
        self.finish(e,'shared_save',answer)
        self.assertEqual(e.doc.changes,{'auto_haptics_gain':100})
        self.assertFalse(e.write_ready)
        self.assertEqual(e.profile_revision, 'loaded')
    def test_other_serial_recovery_cannot_unlock_local_profile_draft(self):
        e,c,new=self.prepare();e.changed('auto_haptics_gain',100)
        other=fresh(new);other['rows']=[dict(ROW,serial_number='other')]
        answer,_=self.transaction(e,c,other,shared=True)
        self.finish(e,'shared_save',answer)
        self.assertEqual(e.doc.changes,{'auto_haptics_gain':100});self.assertFalse(e.write_ready)

    def test_registration_commit_failure_never_enables_or_asks_for_profile_save(self):
        e,c,new=self.prepare();before=e.doc.values['macro_disable'];operations=[]
        c.commit_macros.side_effect=TimeoutError('commit response lost')
        with patch.object(e,'stopped_task',side_effect=lambda kind,op:operations.append(op)):
            e.save_registered_macro(0,new['0'],copy.deepcopy(e.profile_stamp))
        with patch.object(e,'with_client',side_effect=lambda op:op(c)):
            with self.assertRaises(TimeoutError):operations[0]()
        with patch('studio_dialogs.confirm_macro_profile') as confirm:
            self.finish(e,'shared_save',None,'commit response lost');self.root.update_idletasks()
            confirm.assert_not_called()
        self.assertEqual(e.doc.values['macro_disable'],before)
        c.commit_macros.assert_called_once();c.save_slot.assert_not_called();c.save_flash.assert_not_called()
        self.assertIsNone(e.after_shared_save)

    def test_registration_waits_for_recovery_before_prompt_and_preserves_audio_intent(self):
        e,c,new=self.prepare();e.doc.values['macro_disable']=0xffffffff;operations=[]
        with patch.object(e,'stopped_task',side_effect=lambda kind,op:operations.append(op)):
            e.save_registered_macro(0,new['0'],copy.deepcopy(e.profile_stamp))
        with patch.object(e,'with_client',side_effect=lambda op:op(c)),patch.object(recovery,'wait_for_macros',return_value=fresh(new)):
            result=operations[0]()
        self.assertEqual(e.doc.values['macro_disable'],0xffffffff)
        e.resume=True;e._resume_token=(self.ui.run_intent.generation,self.ui._run_route())
        with patch.object(e.parent,'after_idle') as idle:
            self.finish(e,'shared_save',result)
        followup=next(call.args[0] for call in idle.call_args_list if call.args[0].__name__=='continue_save')
        with patch('studio_dialogs.confirm_macro_profile',return_value=False) as confirm,patch.object(self.ui,'start') as start:
            followup();confirm.assert_called_once();start.assert_called_once()
        self.assertEqual(e.doc.values['macro_disable'],0xfffffffe)
        c.save_slot.assert_not_called();c.save_flash.assert_not_called();c.commit_macros.assert_called_once()

if __name__=='__main__':unittest.main()
