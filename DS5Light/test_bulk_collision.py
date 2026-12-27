from test_studio_settings import defaults
import unittest
from studio_settings_protocol import (SettingsClient,PartialApplyError,write_profile_fields,
    EDITABLE,OPTIONAL_FIELDS,LIGHTBAR_FIELDS,RUMBLE_FIELDS,USB_MODE_FIELDS,
    RUMBLE_MODE_FIELDS,EDGE_SERIAL_FIELDS,FIELDS)
from unittest.mock import Mock
d=defaults()
keys=[k for k in d if k in set(EDITABLE)-OPTIONAL_FIELDS-LIGHTBAR_FIELDS-RUMBLE_FIELDS-USB_MODE_FIELDS-RUMBLE_MODE_FIELDS-EDGE_SERIAL_FIELDS and FIELDS[k][2]=='u8']
class Bus:
    def __init__(self, switch):
        self.rev=100
        self.writes=[]
        self.wait=[]
        self.switch=switch
        self.calls=0
    def send_feature_report(self,p):
        self.calls+=1
        self.p=p
        return len(p)
    def get_feature_report(self,report,size):
        p=self.p
        if p[2]==103:
            r=bytearray(64)
            r[:3]=bytes([129,102,103])
            r[4]=int(self.rev>=200)
            r[30:34]=b'REV1'
            r[34:38]=self.rev.to_bytes(4,'little')
            r[42:46]=p[5:9]
            return bytes(r)
        assert p[2]==11
        if p[3]&128 and (p[4]!=int(self.rev>=200) or int.from_bytes(p[5:9],'little')!=self.rev):
            return bytes([129,102,11,3,0]).ljust(64)
        self.writes.append((self.rev,p[3]&127))
        self.rev+=1
        if self.switch and len(self.writes)==1:self.rev=200
        return bytes([129,102,11,0,p[3]&127]).ljust(64)
def measure(n,switch,mode):
    values={k:d[k] for k in keys[:n]}
    bus=Bus(switch)
    c=SettingsClient(bus,sleep=bus.wait.append)
    c.bulk=True
    c.read_fields=Mock(return_value=(values,[]))
    if mode=='poll':
        command=c.command
        def poll(*args):
            if bus.writes and c.profile(include_revision=True)['index']!=0:raise RuntimeError('changed')
            return command(*args)
        c.command=poll
    try:write_profile_fields(c,values,d,dict(guarded_bulk=mode=='guard',index=0,config_token='6400000000000000'))
    except PartialApplyError:
        if not switch or mode=='old':raise
    else:
        if switch and n>19 and mode!='old':raise AssertionError('missing conflict')
    return len(values),bus.writes,bus.calls,bus.calls*128,round(sum(bus.wait)*1000)

class BulkCollisionTests(unittest.TestCase):
    def test_profile_switch(self):
        self.assertEqual(measure(40,True,'old')[1],[(100,19),(200,19),(201,2)])
        self.assertEqual(measure(40,True,'poll')[1],[(100,19)])
        self.assertEqual(measure(40,True,'guard')[1],[(100,18)])
        self.assertEqual(measure(20,True,'guard')[1],[(100,18)])

    def test_write_traffic(self):
        for n,old,poll,guard in ((1,1,1,1),(19,1,1,2),(20,2,3,2),(40,3,5,3)):
            for mode,calls in [('old',old),('poll',poll),('guard',guard)]:
                count,writes,requests,size,wait=measure(n,False,mode)
                self.assertEqual((count,sum(w[1] for w in writes)),(n,n))
                self.assertEqual((requests,size,wait),(calls,calls*128,calls*60))
