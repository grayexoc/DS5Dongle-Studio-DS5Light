"""Exercise the actual Studio HID setup handlers with a deterministic BTstack clock."""
from pathlib import Path
import os
import subprocess
import tempfile

root = Path(__file__).resolve().parents[1]
source = (root / 'src/bt.cpp').read_text(encoding='utf-8')


def section(start, end):
    offset = source.index(start)
    return source[offset:source.index(end, offset)]


code = r"""
#include <cassert>
#include <cstdint>
#include <cstdio>
#include <cstring>
using bd_addr_t = uint8_t[6];
using hci_con_handle_t = uint16_t;
constexpr int ERROR_CODE_SUCCESS=0, MTU_CONTROL=672, MTU_INTERRUPT=672;
constexpr int PSM_HID_CONTROL=17, PSM_HID_INTERRUPT=19;
constexpr int L2CAP_EVENT_CHANNEL_OPENED=1, L2CAP_EVENT_INCOMING_CONNECTION=2;
constexpr int HCI_EVENT_ENCRYPTION_CHANGE=3;
struct btstack_timer_source_t {
    void (*handler)(btstack_timer_source_t *);
    unsigned ms;
    bool active;
};
void btstack_run_loop_remove_timer(btstack_timer_source_t *t){t->active=false;}
void btstack_run_loop_set_timer_handler(btstack_timer_source_t *t,void (*f)(btstack_timer_source_t *)){t->handler=f;}
void btstack_run_loop_set_timer(btstack_timer_source_t *t,unsigned ms){t->ms=ms;}
void btstack_run_loop_add_timer(btstack_timer_source_t *t){assert(!t->active);t->active=true;}
void fire(btstack_timer_source_t &t){assert(t.active);t.active=false;t.handler(&t);}
uint32_t now;
uint32_t get_absolute_time(){return now;}
uint32_t to_ms_since_boot(uint32_t t){return t;}
void bd_addr_copy(bd_addr_t dest,const bd_addr_t src){memcpy(dest,src,6);}
int bd_addr_cmp(const bd_addr_t a,const bd_addr_t b){return memcmp(a,b,6);}
bd_addr_t current_device_addr{1};
uint16_t acl_handle=0,hid_control_cid=0,hid_interrupt_cid=0;
bool link_encrypted, hid_control_open, hid_interrupt_open, hid_channels_failed;
struct {void clear(){}} pairing_backup;
bool new_pair, device_found, bt_inquiring;
struct { void event(uint32_t){} } radio_watch;
int requests, accepts, declines, disconnects, completed, searches, failure, scan_error;
bool bt_is_connected(){return acl_handle!=0;}
bool bt_disconnect(){++disconnects;return true;}
void manual_power_note_activity(){}
void manual_power_expect_disconnect(){}
int gap_inquiry_start(uint8_t units){assert(units>0&&units<=30);++searches;return scan_error;}
int l2cap_packet_handler, control_fifo;
int l2cap_create_channel(int,bd_addr_t,int psm,int,uint16_t *cid){
    ++requests;
    assert(psm==(hid_control_open?PSM_HID_INTERRUPT:PSM_HID_CONTROL));
    *cid=psm+100;
    return failure;
}
void l2cap_accept_connection(int){++accepts;}
void l2cap_decline_connection(int){++declines;}
int l2cap_get_remote_mtu_for_local_cid(int){return 672;}
void dse_on_disconnect(){}
bool queue_try_remove(int*,void*){return false;}
struct Event {uint16_t handle,psm,cid;uint8_t status=0,enabled=1;};
int l2cap_event_channel_opened_get_handle(Event p){return p.handle;}
int l2cap_event_channel_opened_get_psm(Event p){return p.psm;}
int l2cap_event_channel_opened_get_local_cid(Event p){return p.cid;}
int l2cap_event_channel_opened_get_status(Event p){return p.status;}
int l2cap_event_incoming_connection_get_handle(Event p){return p.handle;}
int l2cap_event_incoming_connection_get_psm(Event p){return p.psm;}
int l2cap_event_incoming_connection_get_local_cid(Event p){return p.cid;}
int hci_event_encryption_change_get_connection_handle(Event p){return p.handle;}
int hci_event_encryption_change_get_status(Event p){return p.status;}
int hci_event_encryption_change_get_encryption_enabled(Event p){return p.enabled;}
""" + section('static uint16_t pending_control_cid', 'struct send_element') + section(
    '// All setup events', 'bool bt_edge_connected()') + section(
    'static constexpr uint32_t pairing_window_ms', '// BOOTSEL hold action') + r"""
static void finish_hid_setup(){
    assert(link_encrypted && hid_control_open && hid_interrupt_open);
    ++completed;
}
void event(int type,Event packet){
    switch(type){
""" + section('        case HCI_EVENT_ENCRYPTION_CHANGE:', '        case HCI_EVENT_CONNECTION_REQUEST:') + section(
    '        case L2CAP_EVENT_CHANNEL_OPENED:', '        case L2CAP_EVENT_CHANNEL_CLOSED:') + r"""
    }
}
void begin(bool local){
    cancel_setup_timers();
    acl_handle=7;
    new_pair=local;
    hid_setup_retiring=peer_opened_control=link_encrypted=false;
    hid_control_open=hid_interrupt_open=false;
    pending_control_cid=pending_interrupt_cid=0;
    requests=accepts=declines=disconnects=completed=failure=0;
    arm_hid_setup_timer();
}
int main(){
    begin(true);
    event(3,{7});event(3,{7});
    assert(requests==1);
    event(1,{6,17,117});event(1,{7,17,99});
    assert(!hid_control_open);
    event(1,{7,17,117});
    assert(interrupt_grace_timer.ms==100);
    fire(interrupt_grace_timer);
    assert(requests==2);
    event(1,{7,19,119});event(1,{7,19,119});
    assert(completed==1&&!hid_setup_timer.active);
    puts("PASS local second channel, stale handles/CIDs, duplicate events");
    begin(true);
    event(3,{7});event(1,{7,17,117});event(2,{7,19,50});
    fire(interrupt_grace_timer);
    assert(requests==1&&accepts==1);
    event(1,{7,19,50});assert(completed==1);
    begin(false);
    event(2,{7,17,41});event(1,{7,17,41});
    event(2,{7,19,42});event(1,{7,19,42});
    assert(!completed&&!requests);
    event(3,{7});assert(completed==1&&!requests);
    puts("PASS peer follow-up and both channels preceding encryption");
    begin(false);
    event(3,{7});event(2,{7,17,41});event(1,{7,17,41});
    assert(interrupt_grace_timer.active&&interrupt_grace_timer.ms==1500);
    fire(interrupt_grace_timer);assert(requests==1);
    event(1,{7,19,119});assert(completed==1);
    uint8_t eir[30]={};
    eir[1]=28;eir[2]=1;
    uint8_t fields[]={2,1,0,9,0x10,2,0,0x4c,5,0xe6,0x0c,0,1};
    memcpy(eir+17,fields,sizeof(fields));
    assert(dualsense_eir(eir,30));
    eir[26]=0xf2;eir[27]=0x0d;assert(dualsense_eir(eir,30));
    eir[22]=1;assert(!dualsense_eir(eir,30));eir[22]=2;
    eir[24]=0x99;assert(!dualsense_eir(eir,30));eir[24]=0x4c;
    for(int n=2;n<30;n++){eir[1]=n-2;assert(!dualsense_eir(eir,n));}
    eir[1]=28;eir[17]=255;assert(!dualsense_eir(eir,30));
    assert(controller_candidate(0x2508)&&!controller_candidate(0x2540)&&!controller_candidate(0x2580));
    puts("PASS peer missing Interrupt recovery and peripheral filtering");
    begin(false);event(3,{7});
    assert(hid_setup_timer.ms==8000);
    fire(hid_setup_timer);event(2,{7,19,42});
    assert(disconnects==1&&declines==1&&!requests&&!completed);
    begin(true);fire(hid_setup_timer);event(3,{7});
    assert(disconnects==1&&!requests);
    fire(hid_setup_timer);assert(disconnects==2&&!hid_setup_timer.active);
    begin(true);event(3,{7,0,0,1,0});assert(disconnects==1&&!requests);
    begin(true);failure=1;event(3,{7});assert(disconnects==1&&!completed);
    puts("PASS stalled peer, security timeout, encryption and channel request failure");
    acl_handle=0;new_pair=false;device_found=false;
    now=0xffffff00u;
    bt_bootsel_click_action();assert(searches==1);
    bt_inquiring=false;new_pair=true;pairing_attempt_failed();
    bd_addr_t other{2};
    assert(!pairing_candidate_available(current_device_addr)&&pairing_candidate_available(other));
    now+=499;pairing_search_tick();assert(searches==1);
    now++;scan_error=1;pairing_search_tick();assert(searches==2);
    now+=500;scan_error=0;pairing_search_tick();assert(searches==3&&bt_inquiring);
    now+=4000;assert(pairing_candidate_available(current_device_addr));
    bt_inquiring=false;new_pair=true;pairing_attempt_failed();
    now+=33400;pairing_search_tick();assert(!pairing_window_open&&searches==3);
    new_pair=true;pairing_attempt_failed();pairing_search_tick();assert(searches==3);
    puts("PASS bounded manual retry, candidate cooldown, busy scan, clock wrap and passive idle");
    bt_bootsel_click_action();
    bt_inquiring=false;
    pairing_attempt_failed();
    assert(pairing_search_pending && pairing_candidate_available(current_device_addr));
    now+=500;pairing_search_tick();assert(bt_inquiring);
    puts("PASS peer disconnect resumes explicit search without penalizing the peer");
    bt_inquiring=false;
    new_pair=true;pairing_attempt_failed();
    bd_addr_t third{3};
    current_device_addr[0]=2;
    new_pair=true;pairing_attempt_failed();
    assert(!pairing_candidate_available(current_device_addr));
    bd_addr_t first{1};
    assert(!pairing_candidate_available(first)&&pairing_candidate_available(third));
    puts("PASS two rejected candidates do not replace each other's cooldown");
}
"""

with tempfile.TemporaryDirectory() as folder:
    temp = Path(folder)
    cpp = temp / 'setup.cpp'
    cpp.write_text(code, encoding='utf-8')
    exe = temp / 'setup.exe'
    compiler = os.environ.get('CXX', 'g++')
    command = [compiler]
    if Path(compiler).stem == 'zig':
        command.append('c++')
    subprocess.run([*command, '-std=c++17', str(cpp), '-o', str(exe)], check=True)
    subprocess.run([str(exe)], check=True)
