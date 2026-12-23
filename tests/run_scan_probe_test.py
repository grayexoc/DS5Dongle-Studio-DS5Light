"""Run the scan state and extracted BTstack event paths against a simulated clock."""
from pathlib import Path
import os
import subprocess
import sys
import tempfile

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root / 'tools'))
from read_scan_probe import decode

bt = (root / 'src/bt.cpp').read_text(encoding='utf8')


def part(start, stop):
    i = bt.index(start)
    return bt[i:bt.index(stop, i)]


code = r'''
#include "scan_probe.h"
#include <cassert>
#include <cstdio>
struct hci_cmd_t {uint16_t opcode; const char *format;};
uint32_t now=0, sends=0, enables=0;
uint8_t result=0;
bool credit=true, connected=true;
constexpr int ERROR_CODE_SUCCESS=0,HCI_EVENT_COMMAND_COMPLETE=14,HCI_EVENT_INQUIRY_COMPLETE=1;
uint32_t get_absolute_time(){return now;}
uint32_t to_ms_since_boot(uint32_t t){return t;}
bool hci_can_send_command_packet_now(){return credit;}
unsigned writes=0,reads=0;
uint8_t hci_send_cmd(const hci_cmd_t *cmd){
 if(cmd->opcode==0x0c48){assert(!cmd->format[0]);++reads;}
 else {assert(cmd->opcode==0x0c19);++sends;}
 return result;
}
uint8_t hci_send_cmd(const hci_cmd_t *cmd,int value){
 assert(cmd->opcode==0x0c49&&cmd->format[0]=='1'&&value==0);++writes;return result;
}
uint16_t hci_event_command_complete_get_command_opcode(const uint8_t*p){return p[3]|p[4]<<8;}
const uint8_t* hci_event_command_complete_get_return_parameters(const uint8_t*p){return p+5;}
bool bt_is_connected(){return connected;}
void gap_connectable_control(bool on){enables+=on;}
void gap_discoverable_control(bool on){enables+=on;}
''' + part('static ScanProbe scan_probe;', 'static int8_t bt_rssi') + r'''
void finish(uint8_t event_type){
''' + part('            if (event_type == HCI_EVENT_INQUIRY_COMPLETE &&', '            break;') + r'''
}
void response(uint8_t value,uint8_t rc=0,uint8_t size=7,uint8_t op=0x19){
 uint8_t packet[7]={14,uint8_t(op==0x49?4:5),1,op,0x0c,rc,value};
 switch(14){
''' + part('        case HCI_EVENT_COMMAND_COMPLETE: {', '            if (opcode != HCI_OPCODE_HCI_READ_RSSI)') + r'''
 break;}}
}
int main(){
 auto &p=scan_probe;
 afh.begin(0);credit=false;afh.tick(100);assert(!writes);
 credit=true;afh.tick(200);afh.tick(300);assert(writes==1&&afh.phase==AfhAssessment::Writing);
 response(0,0,7,0x48);assert(afh.phase==AfhAssessment::Writing);
 now=301;response(0,0,6,0x49);assert(afh.phase==AfhAssessment::Read);
 afh.tick(400);assert(reads==1&&afh.phase==AfhAssessment::Reading);
 response(1,0,7,0x48);assert(afh.phase==AfhAssessment::StillOn);
 afh.begin(500);result=12;
 for(unsigned i=0;i<10;i++)afh.tick(500+100*i);
 assert(afh.phase==AfhAssessment::Failed&&writes==4&&afh.status==12);
 result=0;afh.begin(0xffffff00u);afh.tick(0xffffff01u);afh.tick(2000);
 response(0,0,6,0x49);assert(afh.phase==AfhAssessment::Failed&&afh.status==0xfe);
 afh.begin(0);afh.tick(0);response(0,1,6,0x49);assert(afh.phase==AfhAssessment::Failed);
 now=100;afh.begin(0);afh.tick(50);response(0,0,6,0x49);afh.tick(200);
 response(2,0,7,0x48);assert(afh.phase==AfhAssessment::Failed&&afh.status==0xfd);
 afh.begin(0);afh.tick(50);response(0,0,6,0x49);afh.tick(200);
 response(0,0,6,0x48);assert(afh.phase==AfhAssessment::Reading);
 response(0,0,7,0x48);assert(afh.phase==AfhAssessment::VerifiedOff);
 unsigned before=writes;afh.tick(50000);assert(before==writes);now=0;
 p.connect(0);finish(1);assert(!enables&&p.blocked==1);
 p.ready();
 for(now=0;now<60000;now+=5){scan_probe_task(now,false);p.input(now*1000,now);}
 assert(!sends&&!p.samples&&!p.monitoring&&p.blocked==1);
 now=0;bt_scan_monitor(true);scan_probe_task(1499,false);scan_probe_task(1500,true);
 credit=false;scan_probe_task(1501,false);assert(!sends);
 credit=true;scan_probe_task(1600,false);assert(sends==1&&p.pending);
 response(0,0,6);assert(p.pending&&p.mode==255);
 now=1601;response(0);assert(!p.pending&&p.mode==0&&p.reads==1);
 for(int m=1;m<4;++m){now+=17000;bt_scan_monitor(true);scan_probe_task(now,false);response(m);assert(p.mode==m);}
 assert(p.enabled==3);
 now+=17000;bt_scan_monitor(true);scan_probe_task(now,false);response(5);assert(p.mode==255&&p.failures==1);
 now+=17000;bt_scan_monitor(true);scan_probe_task(now,false);response(0,12);assert(p.status==12&&p.mode==255);
 result=7;now+=17000;bt_scan_monitor(true);scan_probe_task(now,false);assert(!p.pending&&p.status==7);
 result=0;now+=17000;bt_scan_monitor(true);scan_probe_task(now,false);scan_probe_task(now+2000,false);
 assert(p.status==0xfe&&p.pending);response(0);assert(p.mode==255&&!p.pending);
 now+=17000;bt_scan_monitor(true);scan_probe_task(now,false);p.disconnect();connected=false;finish(1);assert(enables==2);
 connected=true;p.connect(now);p.ready();bt_scan_monitor(true);response(3);assert(!p.reads&&p.mode==255);
 now+=1500;scan_probe_task(now,false);response(2);assert(p.reads==1&&p.mode==2);
 uint32_t us=0xfffffff0;p.input(us,now);p.input(us+=8000,now+8);p.input(us+=12000,now+20);p.input(us+=26000,now+46);
 scan_probe_task(now,true);p.input(us+10000000,now+10046);
 assert(p.max_us==26000&&p.gaps8==3&&p.gaps12==2&&p.gaps20==1);
 uint8_t bytes[54]{};bt_scan_snapshot(bytes);fwrite(bytes,1,54,stdout);
 bt_scan_monitor(false);assert(!p.monitoring);
 unsigned prior=sends;scan_probe_task(now+50000,false);assert(sends==prior);
 now=0xfffffff0;bt_scan_monitor(true);assert(!p.samples&&!p.reads);
 now+=1500;scan_probe_task(now,false);assert(p.pending);
 now+=30000;scan_probe_task(now,false);assert(!p.monitoring);
 bt_scan_monitor(true);response(3);assert(!p.pending&&!p.reads);
 p.disconnect();bt_scan_monitor(true);assert(!p.monitoring);
}
'''
with tempfile.TemporaryDirectory() as folder:
    cpp = Path(folder) / 'probe.cpp'
    exe = cpp.with_suffix('.exe')
    cpp.write_text(code, encoding='utf8')
    subprocess.run([os.environ.get('CXX', 'g++'), '-std=c++17', '-I'+str(root/'src'),
                    str(cpp), '-o', str(exe)], check=True)
    raw = subprocess.check_output([str(exe)])
    frame = bytes([0x66, 0x1e, 0, 1, 9]) + bytes(4) + raw
    data = decode(frame)
    assert data['afh_assessment_enabled'] is False and data['afh_phase']=='verified_off'
    assert decode(frame[:61]+bytes([0xa6,0]))['afh_assessment_enabled'] is True
    assert decode(frame[:61]+bytes([0xa7,0xfe]))['afh_assessment_enabled'] is None
    assert 'afh_phase' not in decode(frame[:61]+bytes(2))
    assert data['monitoring']
    assert data['page_scan'] and not data['inquiry_scan'] and data['max_gap_us'] == 26000
    assert data['gaps_ge_20ms'] == 1 and data['bt_reports'] == 5 and data['session'] == 2
    assert decode(frame[:10]+bytes([0xfe])+frame[11:])['last_scan_enable'] is None
    print('PASS scan policy, readback, stale events, wrap, suspension and HID decoder')
