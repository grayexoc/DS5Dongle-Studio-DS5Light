"""Check report packing and queue policy for production compact wireless audio."""
from pathlib import Path
import re


root = Path(__file__).resolve().parents[1]
audio = (root/'src/audio.cpp').read_text(encoding='utf8')
bt = (root/'src/bt.cpp').read_text(encoding='utf8')
def number(key):
    return int(re.search(r'#define\s+'+key+r'\s+(\d+)', audio)[1])
large, samples = number('REPORT_SIZE'), number('SAMPLE_SIZE')
small = int(re.search(r'pkt\[(\d+)\]', audio.split('void update_mic_status()',1)[1])[1])
assert (large, samples, small) == (398, 64, 142)
assert 'const unsigned state_size = auto_mode == 0 ? 0 : 65;' in audio
assert 'const unsigned haptic_tag = 11 + state_size;' in audio
assert 'const bool audio = zero_gate::audio(pending_send.data + 1, pending_send.len - 1);' in bt

import subprocess
import tempfile

start = audio.index('        if (auto_mode == 0 && !synthetic_chime && !native_pcm_started')
end = audio.index('        haptic_buf_pos = 0;', start)
code = r"""
#include "zero_gate.h"
#include <vector>
#include <atomic>
#include <cassert>
#define SAMPLE_SIZE 64
#define REPORT_SIZE 398
#define REPORT_ID 0x36
std::vector<std::vector<uint8_t>> sent;
void bt_write(uint8_t *p,int n){sent.emplace_back(p,p+n);}
bool state_native_pcm_resume(){return true;}
void state_set(uint8_t*p,int n){memset(p,42,n);}
bool state_prepare_report(uint8_t*p,bool){state_set(p,63);return true;}
bool audio_mic_active(){return true;}
bool take_speaker_frame(uint8_t*p){if(p)memset(p,90,200);return true;}
bool synthetic_chime=false,native_pcm_started=false,speaker_enabled=true,plug_headset=false;
struct {uint8_t audio_buffer_length=3;} cfg;
uint8_t reportSeqCounter=0,packetCounter=0,packet_peak_l=0,packet_peak_r=0;
int8_t haptic_buf[64]{};
unsigned speaker_payload_size=200;
std::atomic<unsigned> opus_silence_mask{},haptic_packet_peaks{};
uint8_t opus_silence_buf[2][200]{};
zero_gate::Gate gate;
void emit(int auto_mode){
 sent.clear();
""" + audio[start:end] + r"""
}
int main(){
 for(int value=-2;value<=2;value++){
  int peak=value<0?-value:value;
  bool active=zero_gate::active(peak);
  assert(active==(value==-2||value==2));
  gate={};
  for(int i=0;i<2000;i++)gate.observe(48,active,active);
  assert(gate.packet(false)==(active?zero_gate::Output::Full:zero_gate::Output::Idle));
  gate.observe(48,true,false);
  assert(gate.packet(true)==(active?zero_gate::Output::Full:zero_gate::Output::Haptics));
 }
 for(int mode: {1,2}){
  gate={};gate.observe(48,true,false,true);emit(mode);assert(sent.back().size()==142);
  gate.observe(48,true,true,true,true);emit(mode);assert(sent.back().size()==398);
  gate.observe(95999,true,false,true);emit(mode);assert(sent.back().size()==398);
  gate.observe(1,true,false,true);emit(mode);assert(sent.back().size()==142);
  gate.observe(48,true,true);emit(mode);assert(sent.back().size()==398);
 }
 for(int mode=0;mode<3;mode++){
  gate={};
  gate.observe(14399,false,false);emit(mode);assert(sent.back().size()==398);
  auto before=packetCounter;
  gate.observe(1,false,false);emit(mode);assert(sent.size()==unsigned(mode!=0)&&packetCounter==before);
  if(mode)assert(sent.front()[0]==0x31&&sent.front()[65]==42);
  gate.observe(81599,true,false);emit(mode);assert(sent.back().size()==398);
  gate.observe(1,true,false);
  for(int i=0;i<3000;i++){
   for(int j=0;j<64;j++)haptic_buf[j]=int8_t(i+j);
   packet_peak_l=1;emit(mode);
   auto &p=sent.back();
   assert(p.size()==142&&zero_gate::audio(p.data(),142)&&p[4]==0x67&&p[5]==3);
   assert(!memcmp(p.data()+10,haptic_buf,64)&&p[138]==0&&p[141]==0);
   if(mode)assert(sent.front()[0]==0x31&&sent.front()[65]==42);
  }
  memset(haptic_buf,0,64);
  gate.observe(14400,false,false);packet_peak_r=1;emit(mode);assert(sent.back().size()==142);
  gate.observe(14400,false,false);emit(mode);assert(sent.size()==unsigned(mode!=0));
  gate.observe(1,true,true);emit(mode);
  auto &p=sent.back();int tag=mode?142:77;
  assert(p.size()==398&&p[0]==0x36&&p[tag]==0x93&&p[tag+2]==90);
 }
}
"""
with tempfile.TemporaryDirectory() as tmp:
    exe = Path(tmp)/'gate.exe'
    subprocess.run(['g++','-std=c++17','-I'+str(root/'src'),'-x','c++','-','-o',str(exe)],
                   input=code,text=True,check=True)
    subprocess.run([exe],check=True)
print('PASS: 9000 compact reports, silence boundaries, tail, state and speaker resume')
