"""Host checks for the Studio connection and wake paths."""
from pathlib import Path
import subprocess, tempfile, os
root=Path(__file__).resolve().parents[1]
src=root/'src'
bt=(src/'bt.cpp').read_text(encoding='utf8')
wake=(src/'wake.cpp').read_text(encoding='utf8')
main=(src/'main.cpp').read_text(encoding='utf8')
state=(src/'state_mgr.cpp').read_text(encoding='utf8')
def function(text,start):
    i=text.index(start)
    return text[i:text.index('\n}',i)+2]
def block(text,start):
    i=text.index(start)
    return text[i:text.index('\n    }',i)+6]
code=r"""
#include <cassert>
#include <initializer_list>
#include <cstdio>
#include "radio_policy.h"
#include "link_health.h"
namespace speaker {
struct Config {bool lock_volume; int speaker_volume,speaker_gain;} cfg;
Config& get_config() {return cfg;}
struct Fields {bool AllowSpeakerVolume,AllowAudioControl2; int VolumeSpeaker,SpeakerCompPreGain;} state,update;
void apply(){
""" + block(state,'if (!get_config().lock_volume && update.AllowSpeakerVolume)') + block(state,'if (!get_config().lock_volume && update.AllowAudioControl2)') + r"""
}
}
SetupRetry setup_retry;
bool new_pair=true, connected=false, hid_setup_retiring=false, hid_channels_failed=false, link_encrypted=false;
int current_device_addr, acl_handle=9, calls, failed, retired, result, cmd;
int hci_create_connection=1,hci_authentication_requested=2,hci_set_connection_encryption=3;
constexpr int ERROR_CODE_COMMAND_DISALLOWED=12,ERROR_CODE_SUCCESS=0;
bool credit=true;
bool hci_can_send_command_packet_now(){return credit;}
int hci_usable_acl_packet_types(){return 0;}
bool bt_is_connected(){return connected;}
int hci_send_cmd(int *p,...){++calls;cmd=*p;return result;}
void pairing_attempt_failed(){++failed;}
void retire_hid_setup(){++retired;}
""" + function(bt,"static void send_setup_command(") + r"""
bool radio_working=false;
RadioWatch radio_watch;
int hci_read_local_version_information=4;
""" + function(bt,'bool bt_radio_unresponsive(') + r"""
enum {WAKE_IDLE, WAKE_REQUESTED, WAKE_DONE};
int state=WAKE_REQUESTED;
bool host_suspended=true, host_resumed_event=false;
uint64_t state_entered_us=100, suspend_at_us=50;
""" + function(wake,"static void note_host_resume(") + r"""
int main(){
    note_host_resume(8000100);
    assert(!host_suspended && host_resumed_event && !suspend_at_us && state_entered_us==8000100);
    note_host_resume(9000100);assert(state_entered_us==8000100);
    state=WAKE_DONE;host_suspended=true;note_host_resume(12000000);
    assert(state==WAKE_DONE && state_entered_us==8000100);
    setup_retry.start(SetupRetry::Create,0);
    credit=false;send_setup_command(0);assert(calls==0);
    credit=true;result=12;send_setup_command(9);assert(calls==0);
    send_setup_command(10);assert(calls==1&&cmd==1);
    result=0;send_setup_command(20);send_setup_command(30);assert(calls==2&&!failed);
    connected=true;result=12;setup_retry.start(SetupRetry::Auth,50);
    send_setup_command(50);assert(cmd==2);connected=false;
    send_setup_command(60);connected=true;send_setup_command(70);assert(calls==3);
    setup_retry.start(SetupRetry::Encrypt,100);send_setup_command(100);
    assert(cmd==3);send_setup_command(1100);assert(retired==1&&calls==4);
    result=5;connected=false;setup_retry.start(SetupRetry::Create,2000);
    send_setup_command(2000);send_setup_command(2010);assert(failed==1&&calls==5);
    connected=true;link_encrypted=true;setup_retry.start(SetupRetry::Auth,3000);
    send_setup_command(3000);assert(calls==5);

    radio_watch.event(0);credit=true;result=0;
    assert(!bt_radio_unresponsive(5000,false)&&calls==5);
    radio_working=true;credit=false;
    assert(!bt_radio_unresponsive(5001,false)&&calls==5);
    credit=true;result=12;
    assert(!bt_radio_unresponsive(10001,false)&&cmd==4);
    result=0;assert(!bt_radio_unresponsive(15001,false)&&calls==7);
    assert(!bt_radio_unresponsive(20000,false)&&calls==7);
    assert(bt_radio_unresponsive(20001,false));
    radio_watch.reply();assert(!bt_radio_unresponsive(30000,false));
    RadioWatch w;
    using A=RadioWatch::Action;
    assert(w.tick(50000,false)==A::None);
    w.event(0xfffffff0u);
    assert(w.tick(4983,false)==A::None);
    assert(w.tick(4984,false)==A::Query);
    w.sent(4984);
    assert(w.tick(9983,false)==A::None);
    assert(w.tick(9984,false)==A::Recover);
    w.event(9985);
    assert(w.tick(14985,false)==A::Query);
    w.sent(14985);w.reply();
    assert(w.tick(99999,false)==A::None);
    w.event(100000);w.sent(105000);
    assert(w.tick(110000,true)==A::None);
    assert(w.tick(110001,false)==A::None);
    assert(w.tick(115000,false)==A::Query);
    SetupRetry r;
    r.start(SetupRetry::Auth,0xfffffffau);
    assert(r.due(0xfffffffau)); r.defer(0xfffffffau);
    assert(!r.due(3)&&r.due(4));
    assert(!r.expired(993)&&r.expired(994));
    r.clear();assert(!r.due(2000));
    for(unsigned gap: {499u,500u,749u,750u,1000u}){
        LinkHealth h;h.input(100);
        bool current=h.check(100+gap,false)==LinkHealth::Neutral;
        assert(current==(gap>=750));
        printf("gap %u ms: current %d candidate %d\n",gap,current,gap>=500);
    }
    using namespace speaker;
    int checked=0;
    for(int flags=0;flags<8;++flags)for(int vol=0;vol<=127;++vol)for(int gain=0;gain<=7;++gain){
        cfg={bool(flags&4),42,3};update={bool(flags&1),bool(flags&2),vol,gain};apply();
        assert(cfg.speaker_volume==((flags&5)==1?vol:42));
        assert(cfg.speaker_gain==((flags&6)==2?gain:3));++checked;
    }
    printf("speaker control checks %d\n",checked);
}
"""
with tempfile.TemporaryDirectory() as tmp:
    f=Path(tmp)/'radio.cpp'
    f.write_text(code,encoding='utf8')
    exe=f.with_suffix('.exe')
    subprocess.run([os.environ.get('CXX','g++'),'-std=c++17','-I'+str(src),str(f),'-o',str(exe)],check=True)
    subprocess.run([str(exe)],check=True)
for name in ('tud_remote_wakeup()', 'dcd_remote_wakeup(0)'):
    i=wake.index(name)
    assert 'usb_hw->sof_rd' in wake[i-110:i]
startup=main[main.index('    tusb_init('):main.index('    board_init_after_tusb();')]
assert 'usb_detach();' in startup and 'sleep_ms' not in startup
assert 'setup_retry.clear();' in bt[bt.index('case HCI_EVENT_DISCONNECTION_COMPLETE:'):bt.index('acl_handle = HCI_CON_HANDLE_INVALID;',bt.index('case HCI_EVENT_DISCONNECTION_COMPLETE:'))]
audio=(src/'audio.cpp').read_text(encoding='utf8')
oled=(src/'oled_status.cpp').read_text(encoding='utf8')
for meter in ('g_oled_ah_input_peak','g_oled_ah_output_peak'):
    uses=[line.strip() for line in audio.splitlines() if meter in line]
    assert len(uses)==3 and uses[1]==meter+' = 0;'
    assert uses[2].startswith('if (') and ('> '+meter+') '+meter+' = ') in uses[2]
assert 'g_ah_in_peak' not in oled and 'g_ah_out_peak' not in oled
assert 'health.request_signal(' in function(bt,'void bt_get_signal_strength(')
print('PASS: radio timer, retry, wake, startup and independent meters')
