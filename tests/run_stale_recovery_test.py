from pathlib import Path
import os, subprocess, tempfile

root = Path(__file__).resolve().parents[1]
s = (root / 'src/manual_power.cpp').read_text(encoding='utf8')
def function(name):
    start = s.index(name)
    return s[start:s.index('\n}', start)+2] + '\n'

code = r"""
#include <cassert>
#include "manual_power.h"
#include "link_health.h"
using uint = unsigned;
constexpr int SLOT_COUNT = 32;
struct {uint32_t scratch[8];} hw, *watchdog_hw=&hw;
bool watchdog_caused_reboot(){return true;}
bool active_profile_resume_state(uint8_t &slot,uint32_t &fp){slot=3;fp=456;return true;}
uint32_t t;
bool raw_ready=true;
bool online=true, stale=false, suspended=false, automatic=false, saving=false;
int sleeps=0;
bool bt_is_connected(){return online;}
bool bt_is_ready(){return online && raw_ready;}
bool bt_input_stale(){return online && stale;}
bool tud_suspended(){return suspended;}
bool wake_host_is_suspended(){return false;}
int attempts=0;
bool bt_disconnect(){++attempts;return true;}
bool device_auto_dormant(){return automatic;}
bool config_activation_save_pending(){return saving;}
bool config_flush_pending_activation(){return true;}
bool audio_prepare_sleep(){return true;}
void watchdog_reboot(int,int,int){throw 1;}
int rollbacks=0;
void bt_rollback_pending_pairing(){++rollbacks;}
void usb_cancel_reconnect(){}
void usb_detach(){}
void bt_power_off_controller(){}
void enter_dormant(){++sleeps;}
void cancel_sleep(ManualPowerError){assert(false);}
uint32_t get_absolute_time(){return t;}
uint32_t to_ms_since_boot(uint32_t x){return x;}
void tight_loop_contents(){}
""" + s[s.index('constexpr uint32_t kResumeMagic'):s.index('void cancel_sleep')] + ''.join(
    function(key) for key in ('void remember_active_slot()', 'void recover_link(', 'bool manual_power_boot_is_resume()',
                              'void manual_power_note_activity(', 'void manual_power_task()')) + r"""
void step(uint32_t now){ t=now; manual_power_task(); }
int main(){
 LinkHealth h;
 h.input(0);assert(h.check(750,false)==LinkHealth::Neutral);
 h.last_progress=11999;
 assert(h.check(11999,false)==LinkHealth::Probe);
 assert(h.check(12000,false)==LinkHealth::Disconnect);
 h.input(12001);assert(!h.stale);
 raw_ready=false;step(0);step(10000);step(10001);step(12000);step(14000);step(17000);
 assert(attempts==3);
 try {step(18000);assert(false);}catch(int){}
 assert(rollbacks==1 && manual_power_boot_is_resume() && recovery_used);
 raw_ready=true;step(19000);step(79000);assert(!recovery_used);
 step(0);stale=true;step(1000);step(18999);
 stale=false;step(19000);
 stale=true;step(20000);suspended=true;step(50000);suspended=false;step(50001);
 saving=true;step(68001);saving=false;
 try {step(68002);assert(false);}catch(int){}
 assert(manual_power_boot_is_resume() && recovery_used && resume_slot==3 && resume_fingerprint==456);
 stale=false;step(70000);stale=true;step(71000);step(95000);assert(!sleeps);
 automatic=true;step(96000);assert(sleeps==1);
 automatic=false;stale=false;step(100000);step(159999);assert(recovery_used);
 step(160000);assert(!recovery_used);
 stale=true;step(161000);online=false;step(162000);step(200000);
 assert(!link_seen && sleeps==1);
 online=true;stale=false;step(0xfffff000u);stale=true;step(0xfffffff0u);
 step(17983);try {step(17984);assert(false);}catch(int){}
}
"""
with tempfile.TemporaryDirectory() as tmp:
    path = Path(tmp)/'test.cpp'
    path.write_text(code, encoding='utf8')
    exe = Path(tmp)/'test.exe'
    subprocess.run([os.environ.get('CXX','g++'), '-std=c++17', '-I'+str(root/'src'), str(path), '-o', str(exe)], check=True)
    subprocess.run([str(exe)], check=True)
print('PASS: stale link, late input, suspend, pending save, slot resume, restart guard, dormant and timer wrap')
