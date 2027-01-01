import unittest
import numpy as np
from core import Controls, Processor

class ImpactGapTests(unittest.TestCase):
    def test_background_cut_and_impact_exemption(self):
        p = Processor()
        for strength, impact, expected in [
                (0, .9, 1.), (.2, .9, .925), (.4, .9, .85), (1., .9, .85)]:
            p.process(np.zeros((240, 2)), Controls(strength=strength, impact=impact))
            p.fast_energy[:] = p.bg[:] = .01
            p.hold[:] = 0
            p.hold[1] = .01
            target = np.ones(4)
            p._suppress_background(target, np.zeros(4))
            np.testing.assert_allclose(target, [expected, 1., 1., 1.])

    def test_new_energy_and_slider_changes(self):
        p = Processor()
        for controls, expected in [
                (Controls(impact=.45), .925), (Controls(transient=False), .85),
                (Controls(impact=1.), 1.), (Controls(background=False), 1.),
                (Controls(bypass=True), 1.)]:
            p.process(np.zeros((240, 2)), controls)
            p.fast_energy[:] = .04
            p.bg[:] = [.01, .04, 0, 0]
            p.hold[:] = 0
            target = np.ones(4)
            p._suppress_background(target, np.array([0., .2, 0., 0.]))
            np.testing.assert_allclose(target, [1., expected, 1., 1.])

    def test_gap_closes_faster_without_changing_attack(self):
        a,b=Processor(),Processor()
        a.gain[:]=b.gain[:]=1
        target=np.full(4,.2)
        slow=a._gain_ramp(target,240).copy()
        fast=b._gain_ramp(target,240,np.ones(4,dtype=bool)).copy()
        self.assertTrue(np.all(fast[:,-1]<slow[:,-1]))
        self.assertTrue(np.all(fast>=.2))
        a.gain[:]=b.gain[:]=.2
        target[:]=1
        np.testing.assert_array_equal(a._gain_ramp(target,240),b._gain_ramp(target,240,np.ones(4,dtype=bool)))

    def test_profile_defaults_match_firmware(self):
        from studio_backup import _SLOT_DEFAULTS as DEFAULTS
        self.assertEqual(DEFAULTS['rumble_haptic_strength'],100)
        self.assertEqual(DEFAULTS['mix_native_filter'],1)
        self.assertEqual(DEFAULTS['haptics_gain'],1.0)
