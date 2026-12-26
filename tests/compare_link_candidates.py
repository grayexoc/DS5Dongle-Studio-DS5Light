"""Deterministic timing scenarios and a replay of timestamp-only v60 logs."""
import json
import sys
from pathlib import Path

for limit in (750, 1500, 8000):
    arrivals = range(0, 2001, 10)
    print('peer grace ms',limit,'late at fallback',sum(t >= limit for t in arrivals),'of',len(arrivals))
for name in ('usb','cross'):
    data=json.loads((Path(sys.argv[1])/(name+'.json')).read_text())
    start,end=data['data'][1:3]
    count=end['transport']['sent']-start['transport']['sent']
    print(name, 'sent',count,'model bytes original/short/silence', count*398,
          min(count,188)*398+max(0,count-188)*142,min(count,29)*398)
    for key in ('idle','active'):
        rows=data[key]
        print(key,'same timestamp',sum(a[2]==b[2] for a,b in zip(rows,rows[1:])),len(rows))
# Two arrivals in one USB period. Compare latest-only against keeping both.
for rate in (500,1000):
    period=1000000//rate
    for capacity in (1,2):
        queue=[]
        ages=[]
        for now in range(0,1000000,period):
            if now%20000==0:
                queue.extend((now-900,now-100))
            else:
                queue.append(now-100)
            queue=queue[-capacity:]
            ages.append(now-queue.pop(0))
        print(rate,capacity,'mean/max age us',sum(ages)/len(ages),max(ages))
# Route transitions with host AudioControl values. Bit 3 is NoiseCancelEnable.
for incoming in (0,48,8,56):
    print('host control',incoming,'forced',incoming|8,'changed',incoming!=(incoming|8))

# Native 32-frame blocks at 3 kHz. Exercise pause, weak onset and rapid route flips.
def simulate(blocks, short, stop, threshold):
    last_audio=last_voice=0
    sizes=[]
    missed=0
    for index,(speaker,haptic) in enumerate(blocks):
        now=index*32
        if abs(speaker)>threshold:
            last_voice=now
        if max(abs(speaker),abs(haptic))>threshold:
            last_audio=now
        size=398
        if stop and now-last_audio>=900:
            size=0
        elif short and now-last_voice>=6000:
            size=142
        if (speaker and size!=398) or (haptic and not size):
            missed+=1
        sizes.append(size)
    return sum(sizes),missed,sum(a!=b for a,b in zip(sizes,sizes[1:]))

blocks=([(0,0)]*300+[(0,1)]+[(0,200)]*250+[(1,0),(200,0)]+
        [(0,0)]*300+[(1,1),(200,200)]+[(0,0)]*120)
for short,stop in [(False,False),(True,False),(False,True),(True,True)]:
    for threshold in (0,2):
        result=simulate(blocks,short,stop,threshold)
        print('short/stop/threshold',short,stop,threshold,'bytes/missing/transitions',result)
        if threshold==0:assert result[1]==0
assert simulate(blocks,True,True,2)[1]>0
