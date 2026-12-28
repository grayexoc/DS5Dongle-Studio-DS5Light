"""Exercise the side-effect-free decision table from manual_power.cpp without an SDK."""
import re
import unittest
from pathlib import Path

source=(Path(__file__).resolve().parents[1]/'src/manual_power.cpp').read_text(encoding='utf8')


def decide(**overrides):
    args=dict(valid=False, paused=False, expected=False, armed=True, used=False,
              busy=False, lost_ms=3000, search_ms=0, automatic=True)
    args.update(overrides)
    table=source.split('LinkAction link_action(',1)[1].split('{',1)[1].split('}',1)[0]
    for line in table.strip().splitlines():
        match=re.fullmatch(r'(?:if \((.*)\) )?return LinkAction::(\w+);',line.strip())
        assert match, line
        condition,action=match.groups()
        if not condition or eval(condition.replace('&&',' and ').replace('||',' or ').replace('!',' not '),{'__builtins__':{}},args):
            return action
    raise AssertionError('no decision')


class Recovery(unittest.TestCase):
    def test_loss_deadline(self):
        for t in (0,1,750,2999,3000,3001,60000):
            self.assertEqual(decide(lost_ms=t),'Restart' if t>=3000 else 'Wait')
            self.assertEqual(decide(valid=True,lost_ms=t),'Healthy')
        self.assertEqual(decide(lost_ms=(0xA00-0xffffff00)&0xffffffff),'Wait')
        self.assertEqual(decide(lost_ms=(0xAB8-0xffffff00)&0xffffffff),'Restart')

    def test_exclusions(self):
        for key in ('expected','busy','paused'):
            for used in (True,False):
                self.assertNotIn(decide(**{key:True},used=used,search_ms=60000),('Restart','Sleep'))
        self.assertEqual(decide(armed=False),'Normal')
        self.assertEqual(decide(automatic=False),'Normal')

    def test_side_effect_guards(self):
        root=Path(__file__).resolve().parents[1]/'src'
        bt=(root/'bt.cpp').read_text(encoding='utf8')
        self.assertIn('reason == 0x15 || (reason == 0x13 && !health.stale)',bt)
        for start in ('void bt_bootsel_click_action()', 'void bt_bootsel_hold_action()', 'void bt_power_off_controller()'):
            self.assertIn('manual_power_expect_disconnect();',bt.split(start,1)[1].split('\n}',1)[0])
        self.assertIn('if (bt_disconnect()) manual_power_expect_disconnect();',bt)
        self.assertIn('if (dock_detection.requested) manual_power_expect_disconnect();',(root/'main.cpp').read_text(encoding='utf8'))
        self.assertIn('bt_is_ready() && !stale && bt_input_seen()',source)
        self.assertIn('now - ready_since >= 60000',source)
        self.assertIn('suspended || usb_reconnect_pending()',source)
        self.assertIn('if (recovery_used || config_activation_save_pending()) return;',source)

    def test_no_restart_loop(self):
        for t in (0,3000,29999,30000,50000):
            for armed in (True,False):
                self.assertEqual(decide(used=True,armed=armed,search_ms=t),'Sleep' if t>=30000 else 'Wait')
                self.assertEqual(decide(valid=True,used=True,armed=armed,search_ms=t),'Healthy')
