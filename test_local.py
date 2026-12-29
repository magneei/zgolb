"""Tests for the local version: python -m unittest test_local (needs local/requirements.txt)."""

import unittest

import decision
import pulse

# Kamstrup list 2 with made-up ids, as a Tibber Pulse sends it (currents in 0.01 A)
_HEAD = bytes.fromhex("e6e7000f000000000c07e80101010000000080000002190a0e") + b"Kamstrup_V0001"
_IDS = (bytes.fromhex("09060101000005ff0a10") + b"0" * 16 + bytes.fromhex("09060101600101ff0a12") + b"0" * 18)


def _obis(code, value, tag=b"\x06", size=4):
    return bytes.fromhex("0906") + bytes.fromhex(code) + (b"\x00" if value is None else tag + value.to_bytes(size, "big"))


def crc(data):
    """HDLC checksum (CRC-16/X-25), low octet first."""
    value = 0xFFFF
    for octet in data:
        value ^= octet
        for _ in range(8):
            value = (value >> 1) ^ 0x8408 if value & 1 else value >> 1
    return (value ^ 0xFFFF).to_bytes(2, "little")


def frame(l1, l2, l3, power=5000):
    amps = [None if a is None else round(a * 100) for a in (l1, l2, l3)]
    body = (_HEAD + _IDS + _obis("0101010700ff", power) + _obis("0101020700ff", 0)
            + _obis("0101030700ff", 0) + _obis("0101040700ff", 0)
            + _obis("01011f0700ff", amps[0]) + _obis("0101330700ff", amps[1]) + _obis("0101470700ff", amps[2])
            + b"".join(_obis(code, 230, b"\x12", 2) for code in ("0101200700ff", "0101340700ff", "0101480700ff")))
    size = 2 + 3 + 2 + len(body) + 2  # length, addresses and control, header checksum, body, checksum
    head = (0xA000 | size).to_bytes(2, "big") + bytes.fromhex("2b2113")
    head += crc(head)
    return b"\x7e" + head + body + crc(head + body) + b"\x7e"


def _field(number, data):
    size, octets = len(data), b""
    while size > 0x7F:
        octets += bytes([size & 0x7F | 0x80])
        size >>= 7
    return bytes([number << 3 | 2]) + octets + bytes([size]) + data


def envelope(*frames):
    return pulse.ENVELOPE_PREFIX + b"".join(
        _field(2, b"\x09" + bytes(8) + _field(2, b"HAN") + _field(3, f)) for f in frames)


class PulseTest(unittest.TestCase):
    def read(self, payload):
        return pulse.PulseReader().read(payload)

    def test_single_frame_and_envelope(self):
        self.assertEqual(self.read(frame(12.34, 1.5, 11)), [{"L1": 12.34, "L2": 1.5, "L3": 11.0}])
        self.assertEqual(self.read(envelope(frame(1, 2, 3), frame(4, 5, 6))),
                         [{"L1": 1, "L2": 2, "L3": 3}, {"L1": 4, "L2": 5, "L3": 6}])

    def test_flag_octet_inside_the_values(self):
        # 0x7E is also the frame delimiter: 1.26 A = 126 = 0x7E
        self.assertEqual(self.read(envelope(frame(1.26, 1.26, 1.26))), [{"L1": 1.26, "L2": 1.26, "L3": 1.26}])

    def test_line_not_sent_is_none(self):
        self.assertEqual(self.read(frame(10, None, 11)), [{"L1": 10, "L2": None, "L3": 11}])

    def test_every_single_corrupt_octet_is_rejected(self):
        good = frame(20.19, 16.26, 22.98)
        expected = {"L1": 20.19, "L2": 16.26, "L3": 22.98}
        for i in range(1, len(good) - 1):
            bad = bytearray(good)
            bad[i] ^= 0x10
            self.assertIn(self.read(bytes(bad)), ([], [expected]), i)

    def test_other_messages_give_nothing(self):
        for payload in (b"", b"Hello", b"Debug: rebooting", b'{"status": {"rssi": -60}}', pulse.ENVELOPE_PREFIX):
            self.assertEqual(self.read(payload), [])

    def test_cut_envelope_never_gives_wrong_values(self):
        whole = envelope(frame(1, 2, 3), frame(4, 5, 6))
        for size in range(len(whole)):
            try:
                readings = self.read(whole[:size])
            except (ValueError, IndexError):
                continue
            self.assertIn(readings, ([], [{"L1": 1, "L2": 2, "L3": 3}]), size)


class ImplausibleTest(unittest.TestCase):
    def check(self, l1, l2, l3):
        return decision.implausible({"L1": l1, "L2": l2, "L3": l3})

    def test_real_readings_are_fine(self):
        for lines in ((10.87, 0.9, 11.08), (20.7, 20.79, 21.59), (43.19, 38.16, 18.2), (0.4, 0.3, 0.5), (0, 0, 0)):
            self.assertIsNone(self.check(*lines), lines)

    def test_l2_not_measured(self):
        self.assertIsNotNone(self.check(20, None, 21))
        self.assertIsNotNone(self.check(20, 0, 21))   # near-equal L1 and L3: only the exact 0 gives it away
        self.assertIsNotNone(self.check(20, 0.0, 9))

    def test_impossible_sum_and_sign(self):
        self.assertIsNotNone(self.check(5, 5, 25))
        self.assertIsNotNone(self.check(-4, 5, 5))


class DeciderTest(unittest.TestCase):
    config = {"current-threshold": 25}

    def decider(self, reading, seconds=300):
        decider = decision.Decider(self.config, 0)
        for t in range(0, seconds + 1, 10):
            decider.add_meter(t, dict(zip(("L1", "L2", "L3"), reading)))
        return decider

    def test_two_phase_snapshot(self):
        # 18.12.2026 21:28, checked by hand: 16 A
        result = self.decider((20.19, 16.26, 22.98)).decide(300, [7.34, 0, 7.45])
        self.assertEqual((result["amps"], result["modes"]), (16, [2]))

    def test_overloaded_house_gives_minimum(self):
        self.assertEqual(self.decider((30, 27, 18)).decide(300, [3.5, 0, 3.5])["amps"], 6)

    def test_no_meter_data_gives_failsafe(self):
        decider = self.decider((10, 10, 10))
        self.assertGreater(decider.decide(400, [0, 0, 0])["amps"], 6)
        result = decider.decide(601, [0, 0, 0])
        self.assertEqual((result["amps"], result["house"]), (6, None))

    def test_meter_without_l2_gives_failsafe(self):
        for l2 in (0, None):
            decider = self.decider((11, l2, 11))
            self.assertEqual(decider.decide(300, [0, 0, 0])["amps"], 6)
            self.assertEqual(sum(decider.rejected.values()), 31)

    def test_no_answer_while_warming_up(self):
        self.assertIsNone(self.decider((10, 10, 10), 50).decide(50, [0, 0, 0])["amps"])

    def test_window_drops_old_samples(self):
        window = decision.Window()
        window.add(0, [10])
        window.add(200, [20])
        self.assertEqual(window.mean(300), [15])
        self.assertEqual(window.mean(301), [20])
        self.assertIsNone(window.mean(501))


if __name__ == "__main__":
    unittest.main()
