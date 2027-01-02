"""Run with python -B -m unittest benchmarks.test_campaign_dataset."""
import base64
import binascii
from collections import Counter
import re
from struct import unpack_from
import unittest
import zlib

if __package__:
    from .campaign_dataset import campaign, sample
else:
    from campaign_dataset import campaign, sample


class CampaignDatasetTests(unittest.TestCase):
    def test_mixed_roster(self):
        modes, senders, digests = Counter(), Counter(), Counter()
        recipients, companies, openings = set(), set(), set()
        stream = campaign()
        self.assertIs(iter(stream), stream)
        for i, mail in enumerate(stream, 1):
            self.assertEqual((mail.index, mail.sender_id), (i, (i - 1) % 4 + 1))
            self.assertEqual(mail.recipient, f"alex{i:04d}@dealer{i:04d}.example.com")
            self.assertIn(mail.company, mail.opening)
            self.assertIn(mail.opening, mail.body_text)
            self.assertIn(mail.opening, mail.body_html)
            self.assertTrue(90 <= len(mail.body_text.split()) <= 110)
            modes[mail.mode] += 1
            senders[mail.sender] += 1
            digests.update(mail.image_sha256)
            recipients.add(mail.recipient)
            companies.add(mail.company)
            openings.add(mail.opening)
        self.assertEqual([len(recipients), len(companies), len(openings)], [1000] * 3)
        self.assertEqual(senders, {f"outreach{i}@lab.example.com": 250 for i in range(1, 5)})
        self.assertEqual(modes, dict(shared=300, grouped=200, unique=200, multi=200, plain=98, large=2))
        self.assertEqual((digests.total(), len(digests)), (1502, 408))

    def test_order_and_replay(self):
        first = sample(1, "multi")
        a, b, c, d = first.images
        self.assertEqual(a, d)
        self.assertEqual(len({a, b, c}), 3)
        self.assertEqual(a, sample(50, "shared").images[0])
        self.assertEqual(b, sample(6, "grouped").images[0])
        self.assertNotEqual(b, sample(2, "grouped").images[0])
        self.assertNotEqual(c, sample(2, "unique").images[0])
        self.assertEqual(first, next(campaign("multi", count=1)))
        self.assertEqual(sample(478), sample(478, "large"))
        self.assertNotIn("<img", sample(1, "plain").body_html)
        for i in (0, 1001, True, 1.5):
            with self.assertRaises(ValueError):
                sample(i)
            with self.assertRaises(ValueError):
                campaign(count=i)
        with self.assertRaises(ValueError):
            sample(1, "unknown")

    def test_inline_png_and_damaged_base64(self):
        pattern = r'src="data:image/png;base64,([^"]+)"'
        corrupt, = re.findall(pattern, sample(1, "broken").body_html)
        with self.assertRaises(binascii.Error):
            base64.b64decode(corrupt, validate=True)
        for mail in (sample(2, "multi"), sample(999)):
            encoded = re.findall(pattern, mail.body_html)
            self.assertEqual(tuple(base64.b64decode(x, validate=True) for x in encoded), mail.images)
            for data in mail.images:
                self.assertEqual(data[:8], b"\x89PNG\r\n\x1a\n")
                if mail.mode == "large":
                    self.assertTrue(2 * 2**20 < len(data) < 4 * 2**20)
                pos = 8
                chunks = {}
                for expected in (b"IHDR", b"IDAT", b"IEND"):
                    size, tag = unpack_from(">I4s", data, pos)
                    self.assertEqual(tag, expected)
                    end = pos + 8 + size
                    self.assertEqual(unpack_from(">I", data, end)[0], zlib.crc32(data[pos+4:end]))
                    chunks[tag] = data[pos+8:end]
                    pos = end + 4
                self.assertEqual(pos, len(data))
                w, h, depth, kind, *flags = unpack_from(">IIBBBBB", chunks[b"IHDR"])
                self.assertEqual([depth, kind, *flags], [8, 2, 0, 0, 0])
                raw = zlib.decompress(chunks[b"IDAT"])
                self.assertEqual(len(raw), h * (1 + 3 * w))
                self.assertEqual(raw[::1 + 3 * w], bytes(h))


if __name__ == "__main__":
    unittest.main()
