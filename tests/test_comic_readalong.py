import tempfile
import unittest
from concurrent.futures import Future
from pathlib import Path

from PIL import Image, ImageDraw

import build


class ComicReadAlongTests(unittest.TestCase):
    def test_sentence_case_preserves_i_and_sentence_starts(self):
        self.assertEqual(
            build.sentence_case("WAIT! I THINK WE FOUND IT. ARE YOU READY?"),
            "Wait! I think we found it. Are you ready?",
        )

    def test_story_items_filters_front_matter(self):
        items = [
            {"kind": "caption", "text": "ISBN 978-0-123456-78-9", "spoken": "ISBN 978-0-123456-78-9"},
            {"kind": "caption", "text": "WRITTEN BY SOMEONE", "spoken": "Written by someone"},
            {"kind": "speech", "text": "HELLO THERE!", "spoken": "Hello there!"},
            {"kind": "caption", "text": "42", "spoken": "42"},
        ]
        kept = build.story_items(items)
        self.assertEqual([i["spoken"] for i in kept], ["Hello there!"])

    def test_snap_boxes_grows_to_balloon_without_swallowing_neighbor(self):
        with tempfile.TemporaryDirectory() as tmp:
            img_path = Path(tmp) / "page.png"
            im = Image.new("RGB", (400, 400), (20, 20, 20))
            draw = ImageDraw.Draw(im)
            # Enclosed white balloon
            draw.rectangle([40, 40, 180, 140], fill=(245, 245, 245), outline=(0, 0, 0), width=4)
            # Second separate enclosed white balloon
            draw.rectangle([220, 200, 360, 320], fill=(245, 245, 245), outline=(0, 0, 0), width=4)
            im.save(img_path)

            items = [
                {"kind": "speech", "text": "Hi!", "bbox_2d": [200, 175, 350, 275]},
                {"kind": "speech", "text": "Hey!", "bbox_2d": [625, 575, 825, 725]},
            ]
            build.snap_boxes(img_path, items)
            b0, b1 = items[0]["box_px"], items[1]["box_px"]
            # Balloon 0 should expand close to [44, 44, 176, 136] without touching balloon 1
            self.assertLessEqual(b0[0], 50)
            self.assertGreaterEqual(b0[2], 170)
            self.assertLess(b0[2], b1[0])

    def test_build_pdf_embeds_page_open_and_balloon_sound_actions(self):
        try:
            import pikepdf
            import pymupdf  # noqa: F401
        except ImportError:
            self.skipTest("pymupdf/pikepdf not installed")

        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            img_path = tdir / "001.png"
            Image.new("RGB", (200, 300), (240, 240, 240)).save(img_path)
            out_pdf = tdir / "out.pdf"

            items = [{"kind": "speech", "text": "Hello!", "box_px": [20, 30, 120, 90]}]
            fut = Future()
            fut.set_result(([b"OggS-balloon-1"], b"OggS-page-1"))

            build.build_pdf([img_path], [items], [fut], out_pdf)
            self.assertTrue(out_pdf.is_file())

            with pikepdf.open(out_pdf) as pdf:
                self.assertEqual(len(pdf.pages), 1)
                page = pdf.pages[0]
                self.assertEqual(bytes(page.obj.AA.O.Sound.read_raw_bytes()), b"OggS-page-1")
                self.assertEqual(len(page.obj.Annots), 1)
                self.assertEqual(bytes(page.obj.Annots[0].A.Sound.read_raw_bytes()), b"OggS-balloon-1")


if __name__ == "__main__":
    unittest.main()
