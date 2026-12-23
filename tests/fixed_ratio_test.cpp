#include "speaker_resample.h"
#include "resample.h"
#include <algorithm>
#include <chrono>
#include <cstdio>
#include <cassert>
#include <random>
#include <cstring>

static volatile float checksum;
template<class F> double timing(F f) {
    double times[7];
    for (auto &t: times) {
        auto start=std::chrono::steady_clock::now();
        for(int i=0;i<20000;++i) f(i);
        t=std::chrono::duration<double,std::nano>(std::chrono::steady_clock::now()-start).count()/20000;
    }
    std::sort(times,times+7);
    return times[3];
}
int main(){
    std::mt19937 rng(45);
    WDL_Resampler w;
    w.SetMode(true,0,false); w.SetRates(51200,48000); w.SetFeedMode(true); w.Prealloc(2,512,480);
    float in[1024]{},old[960],next[960];
    auto before=[&](int k){
        float *p;
        int n=w.ResamplePrepare(512,2,&p);assert(n==512);
        std::copy_n(in,1024,p);
        int count=w.ResampleOut(old,n,480,2);assert(count==480);
        checksum=old[k%960];
    };
    auto after=[&](int k){speaker_resample(in,next);checksum=next[k%960];};
    float err=0;
    for(int block=0;block<10000;++block){
        for(float &x:in)x=block==0?0.f:float(int32_t(rng()))/2147483648.f;
        before(block);after(block);
        for(int i=0;i<960;i++)err=std::max(err,std::abs(old[i]-next[i]));
    }
    printf("speaker max error %.9g before/after ns %.0f %.0f\n",err,timing(before),timing(after));
    assert(err<3e-7f);
    float a[1024],b[1024],*first=a,*second=b;
    auto copy=[&](int k){first[0]=k;std::memcpy(second,first,sizeof(a));checksum=second[k%1024];};
    auto swap=[&](int k){first[0]=k;std::swap(first,second);checksum=second[k%1024];};
    std::copy_n(in,1024,a);std::copy_n(in,1024,b);
    printf("handoff memcpy/swap ns %.1f %.1f\n",timing(copy),timing(swap));
    for(int mode=0;mode<2;++mode){
        WDL_Resampler h; h.SetMode(true,0,false); h.SetRates(48000,3000); h.SetFeedMode(true);
        int pos=0,mismatch=0,total=0;
        for(int i=0;i<10000;++i){
            int n=mode?1+rng()%48:48;
            float* p;int got=h.ResamplePrepare(n,2,&p);assert(got==n);
            for(int j=0;j<n;j++){p[j*2]=pos+j;p[j*2+1]=-p[j*2];}
            int m=h.ResampleOut(old,n,n/4,2);
            for(int j=0;j<m;j++){assert(old[j*2]==total*16 && old[j*2+1]==-total*16);total++;}
            pos+=n;
            if(total!=(pos+15)/16)++mismatch;
        }
        if (!mode) assert(mismatch==0);
        printf("haptic mode %d differing read boundaries %d/10000\n",mode,mismatch);
    }
}
