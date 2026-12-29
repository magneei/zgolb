"""Read meter currents from the raw MQTT messages of a Tibber Pulse on the HAN port (no cloud).

The Pulse sends either one HDLC frame per message (the first minutes after it starts) or an "envelope"
with the frames of about 10 seconds. The envelope is a small protobuf message: field 1 is always 44252,
and each field 2 is a record whose field 2 is the kind ("HAN") and field 3 the HDLC frames. Tibber does
not document this; it is described in github.com/toreamun/amshan-homeassistant (tibber_pulse.py).
The frames are decoded by amshan, which knows Aidon, Kaifa and Kamstrup meters and checks the checksum.
"""

from han.autodecoder import AutoDecoder
from han.hdlc import HdlcFrameReader

ENVELOPE_PREFIX = b"\x08\xdc\xd9\x02"
LINES = ("L1", "L2", "L3")


def _varint(data, pos):
    value = shift = 0
    while True:
        octet = data[pos]
        pos += 1
        value |= (octet & 0x7F) << shift
        if octet < 0x80:
            return value, pos
        shift += 7


def _fields(data):
    """Yield (field number, value) of a protobuf message. Raises ValueError/IndexError if it is malformed."""
    pos = 0
    while pos < len(data):
        key, pos = _varint(data, pos)
        wire_type = key & 7
        if wire_type == 0:
            value, pos = _varint(data, pos)
        else:
            if wire_type == 2:
                size, pos = _varint(data, pos)
            elif wire_type in (1, 5):
                size = 8 if wire_type == 1 else 4
            else:
                raise ValueError(f"unknown wire type {wire_type}")
            if pos + size > len(data):
                raise ValueError("message is cut")
            value = data[pos:pos + size]
            pos += size
        yield key >> 3, value


def _frame_data(payload):
    """Return the HDLC data in a message: one item per envelope record, or the message itself."""
    if payload.startswith(ENVELOPE_PREFIX):
        records = [dict(_fields(value)) for number, value in _fields(payload) if number == 2]
        return [record[3] for record in records if record.get(2) == b"HAN" and 3 in record]
    if payload.startswith(b"\x7e"):
        return [payload]
    return []  # status JSON and debug text from the Pulse


class PulseReader:
    def __init__(self):
        self.decoder = AutoDecoder()

    def decode(self, payload):
        """Return amshan's values for each valid meter frame in an MQTT message, oldest first.

        Status text and frames with a bad checksum give nothing. Raises ValueError or IndexError for a
        malformed envelope."""
        frames = []
        for data in _frame_data(bytes(payload)):
            for frame in HdlcFrameReader(use_octet_stuffing=False).read(data):
                if not frame.is_valid or not frame.payload:
                    continue
                frames.append(self.decoder.decode_message(frame) or {})
        return frames

    def read(self, payload):
        """Return the current readings in an MQTT message, oldest first: [{"L1": .., "L2": .., "L3": ..}].

        A line the meter does not report is None. Frames without currents (list 1, only power) give no
        reading."""
        return [{line: values.get(f"current_{line.lower()}") for line in LINES}
                for values in self.decode(payload)
                if any(f"current_{line.lower()}" in values for line in LINES)]
