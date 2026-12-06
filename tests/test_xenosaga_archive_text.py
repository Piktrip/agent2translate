"""Synthetic fixtures only. Retail-disc checks use the local project."""
import struct
import unittest

from a2t.games.xenosaga import tables, text, think
from a2t.games.xenosaga.plugin import _is_visible_text


def words(*values):
    return struct.pack("<" + "H" * len(values), *values)


def script(raw, timer=0):
    # One set and spawn, init and attack both pointing to the same MSG.
    prefix = words(2, 14, 1, 24, 0, 0, 0, 33, 10, 24, 0, 0)
    return prefix + words(33) + raw + b"\0" * (2 - len(raw) % 2) + words(timer, 0)


def archive(*entries):
    entries = [think.pad_entry(e) for e in entries]
    return (struct.pack("<I", len(entries) * 4) + b"".join(
        struct.pack("<I", sum(map(len, entries[:i + 1]))) for i in range(len(entries))
    )).ljust(64, b"\0") + b"".join(entries)


class EventSymbols(unittest.TestCase):
    def test_allowed_pairs_round_trip_and_width(self):
        pairs = bytes.fromhex("a1fb a1df a2a4 a2a2 a2f6 a2aa a2ab a1fe a1da a1db a3d8 a1a9")
        raw = b"Press " + pairs
        self.assertTrue(_is_visible_text(raw))
        self.assertEqual(text.decode(pairs), "○×△□♪→←◇【】Ｘ？")
        self.assertEqual(text.encode(text.decode(raw)), raw)
        font = text.Font(bytes(0x78240))
        self.assertEqual(text.measure(pairs, font), [20 * 12])
        self.assertEqual(text.measure(bytes.fromhex("1901 a3d8"), font), [5])
        self.assertEqual(text.encode("…", euc=text.euc_preferences(b"Go\xa1\xc4")), b"\xa1\xc4")
        self.assertEqual(text.encode("…"), b"#62")

    def test_excludes_japanese_and_identifiers(self):
        for raw in (b"Press \xa4\xa2", b"Press \xb0\xa1", b"Press \xa2!",
                    b"/[label(Name)]\xa1\xfb", b"A \xa1\xfb", b"known_file.evt"):
            self.assertFalse(_is_visible_text(raw), raw)
        self.assertTrue(_is_visible_text(b"\xa1\xa6"))  # existing ID compatibility


class ThinkMessages(unittest.TestCase):
    def test_inline_and_relocated_messages_keep_vm_operands(self):
        raw = b"Sample\n\x1e\x02\x1fText"
        data = script(raw, timer=60)
        msg, = think.messages(data)
        self.assertEqual((msg.pc, msg.raw, msg.timer), (24, raw, 60))
        self.assertEqual(think.rebuild(data, {}), data)
        self.assertEqual(think.rebuild(data, {msg.pc: raw}), data)
        for target in (b"Short", b"X" * len(raw), b"Longer " + raw):
            rebuilt = think.rebuild(data, {msg.pc: target})
            readback, = think.messages(rebuilt)
            self.assertEqual((readback.raw, readback.timer), (target, 60))
            self.assertEqual(rebuilt[:24], data[:24])
            self.assertEqual(rebuilt[msg.next_pc:len(data)], data[msg.next_pc:])
        with self.assertRaisesRegex(ValueError, "thinkBuf"):
            think.rebuild(data, {msg.pc: b"X" * think.SLOT})

    def test_scene_entry_positions_and_adjacent_arx_are_preserved(self):
        data = archive(b"alpha", script(b"Example"), b"", b"ARX\0unchanged")
        self.assertEqual(think.rebuild_scene(data, {}), data)
        new_script = think.rebuild(script(b"Example"), {24: b"Grown " * 20})
        rebuilt = think.rebuild_scene(data, {1: new_script})
        _, before = think.scene_entries(data)
        _, after = think.scene_entries(rebuilt)
        for i in (0, 2, 3):
            a, b = before[i]
            c, d = after[i]
            self.assertEqual(data[a:b], rebuilt[c:d])
        a, b = after[1]
        self.assertEqual(rebuilt[a:b], think.pad_entry(new_script))
        with self.assertRaisesRegex(ValueError, "ARX-packed"):
            think.rebuild_scene(data, {3: new_script})


class DataTables(unittest.TestCase):
    def test_event_item_reflows_within_record(self):
        data = b"Name\0Details\0".ljust(128, b"\0") + bytes(254 * 128)
        first, second, *_ = tables.fields(tables.EVT_ITEM, data)
        result = tables.rebuild(tables.EVT_ITEM, data, {first.key: b"New Name", second.key: b"New Details"})
        a, b, *_ = tables.fields(tables.EVT_ITEM, result)
        self.assertEqual((a.raw, b.raw, len(result)), (b"New Name", b"New Details", len(data)))
        with self.assertRaisesRegex(ValueError, "slot holds 128"):
            tables.rebuild(tables.EVT_ITEM, data, {first.key: b"X" * 100, second.key: b"Y" * 100})

    def test_casino_fixed_slots(self):
        data = bytearray(0x1D40)
        data[13:16] = b"abc"  # nonzero bytes after the field terminator
        data = bytes(data)
        name, desc, *_ = tables.fields(tables.CASINO, data)
        built = tables.rebuild(tables.CASINO, data, {desc.key: b"X" * desc.max_bytes})
        self.assertEqual(built[desc.key:desc.key + 80], b"X" * 79 + b"\0")
        self.assertEqual(built[:desc.key], data[:desc.key])
        self.assertEqual(tables.rebuild(tables.CASINO, data, {name.key: b"Q"})[12:16], b"Q\0bc")
        with self.assertRaisesRegex(ValueError, "limit is 39"):
            tables.rebuild(tables.CASINO, data, {name.key: b"X" * 40})

    def test_mapex_blocks_reflow_without_moving_start_addresses(self):
        def block(string, count, size):
            return ((string + b"\0") * count).ljust(size, b"\0")

        data = block(b"Info", 23, 0x3C0) + block(b"Item", 23, 0x180) + block(b"Map", 18, 0x240)
        desc, name, place, *_ = tables.fields(tables.MAPEX, data)
        replacements = {desc.key: b"First longer info", name.key: b"Long name", place.key: b"Elsewhere"}
        rebuilt = tables.rebuild(tables.MAPEX, data, replacements)
        for start, raw in replacements.items():
            self.assertEqual(rebuilt[start:start + len(raw) + 1], raw + b"\0")
        self.assertEqual(len(rebuilt), len(data))

    def test_card_pointer_relocation_and_glyphs(self):
        start = 16 + 36
        data = (words(1, 0) + b"CardData1.10" + bytes(24)
                + struct.pack("<III", start, start + 7, 0) + b"Card#s\0Line 1$Line 2@!\0")
        name, caption = tables.fields(tables.CARD, data)
        self.assertEqual(name.font_bytes, b"Card's")
        self.assertEqual(caption.font_bytes, b"Line 1\nLine 2,!")
        translation = text.encode("DE: ä, ’\n@ and $")
        self.assertEqual(tables.card_font_bytes(tables.card_storage(translation)), translation)
        built = tables.rebuild(tables.CARD, data, {name.key: b"Longer name", caption.key: translation})
        a, b = tables.fields(tables.CARD, built)
        self.assertEqual((a.font_bytes, b.font_bytes), (b"Longer name", translation))
        self.assertGreater(struct.unpack_from("<I", built, caption.key)[0], start + 7)
        with self.assertRaisesRegex(ValueError, "load buffer"):
            tables.rebuild(tables.CARD, data, {caption.key: b"X" * tables.CARD_SLOT})


if __name__ == "__main__":
    unittest.main()
