"""Bake a comic into a read-along PDF that Okular plays by itself.

    python build.py COMIC.cbz|IMAGE_DIR OUT.pdf [--pages 20-22] [--model qwen3.5:4b]

Stages (each cached under work/<name>/ so reruns are cheap):
  1. extract  - local vision model lists the lettering in reading order with boxes (extract.py)
  2. tidy     - text-only pass turns ALL CAPS lettering into sentence case for the voice
  3. snap     - widen each model box to the balloon it sits in (light connected region)
  4. voice    - Kokoro af_heart 0.9, the same voice as the Minecraft letter bank
  5. pdf      - one image page per comic page; a page-open Sound action reads the page,
                and an invisible Link over each balloon replays that balloon when clicked.

Okular plays page-open actions only in presentation mode (part/presentationwidget.cpp);
balloon links work in every mode. Sounds are embedded OGG files: Okular hands the raw
stream to QMediaPlayer, which sniffs the container, so the PDF stays one portable file.
"""

import argparse
import json
import re
import subprocess
import sys
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

from extract import OLLAMA, ask

ROOT = Path(__file__).resolve().parent
VOICE = {"lang": "a", "voice": "af_heart", "speed": 0.9}
SAMPLE_RATE = 24000
ITEM_GAP = 0.6
PAGE_LEAD = 0.4
# Kokoro comes out near -25 LUFS, about 10 dB under normal media; bring every clip to -16 LUFS with a peak ceiling.
LOUDNESS = "loudnorm=I=-16:TP=-1.5:LRA=11"
IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp"}


# ---------- input ----------

def page_images(source: Path, work: Path, pages: range | None) -> list[Path]:
    if source.is_dir():
        files = sorted(p for p in source.iterdir() if p.suffix.lower() in IMAGE_SUFFIXES)
    else:
        out = work / "pages"
        out.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(source) as archive:
            names = sorted(n for n in archive.namelist() if Path(n).suffix.lower() in IMAGE_SUFFIXES)
            files = []
            for index, name in enumerate(names):
                target = out / f"{index + 1:03d}{Path(name).suffix.lower()}"
                if not target.exists():
                    target.write_bytes(archive.read(name))
                files.append(target)
    if pages:
        files = [f for i, f in enumerate(files, 1) if i in pages]
    return files


# ---------- 1-2: extract and tidy ----------

def sentence_case(text: str) -> str:
    """Fallback when the model rewrites words: lower everything, then capitalise sentence starts and 'I'."""
    text = re.sub(r"(^|[.!?][\"']?\s+)([\"']?)([a-z])", lambda m: m.group(1) + m.group(2) + m.group(3).upper(), text.lower())
    return re.sub(r"\bi\b", "I", text)


def tidy(model: str, texts: list[str]) -> list[str]:
    """Sentence-case comic lettering, keeping names capitalised. Shouting words stay as one '!'."""
    if not texts:
        return []
    prompt = (
        "These are lines of comic lettering written in ALL CAPS. Rewrite each in normal sentence case "
        "for a voice actor: capitalise sentence starts, 'I', and names; keep every word and punctuation mark. "
        "Return {\"lines\": [...]} with the same number of lines in the same order.\n"
        + json.dumps(texts)
    )
    body = {
        "model": model, "stream": False, "think": False,
        "messages": [{"role": "user", "content": prompt}],
        "format": {"type": "object", "properties": {"lines": {"type": "array", "items": {"type": "string"}}}, "required": ["lines"]},
        "options": {"temperature": 0},
    }
    request = urllib.request.Request(OLLAMA, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=300) as response:
        lines = json.loads(json.load(response)["message"]["content"])["lines"]
    # Reject a rewrite that changed the words, not just their case.
    words = lambda s: re.sub(r"[^a-z']+", " ", s.lower()).split()
    return [new if len(lines) == len(texts) and words(new) == words(old) else sentence_case(old)
            for old, new in zip(texts, lines if len(lines) == len(texts) else texts)]


def read_page(model: str, image: Path, cache: Path) -> list[dict]:
    if cache.exists():
        return json.loads(cache.read_text())
    items, seconds = ask(model, str(image))
    items = [i for i in items if i.get("text", "").strip()]
    for item, spoken in zip(items, tidy(model, [i["text"] for i in items])):
        # Kokoro can spell short all-caps words as letters ("UP" -> U.P.), so nothing stays shouted.
        item["spoken"] = sentence_case(spoken) if spoken.isupper() else spoken
    print(f"  {image.name}: {len(items)} items in {seconds:.1f}s", file=sys.stderr)
    cache.write_text(json.dumps(items, indent=1))
    return items


# Front matter a five-year-old should not sit through. Matched on the tidied text.
NOT_STORY = re.compile(
    r"isbn|lccn|©|\(c\) \d{4}|all rights reserved|trademark|published by|printed in|library of congress|"
    r"cataloging|first (print )?edition|\.com\b|\b(written|lettered|colou?red|inked|penciled|edited|designed) by\b|"
    r"\b(editor|publisher|designer|president|vice president|technician|officer)\b|^\s*\d+\s*$",
    re.IGNORECASE,
)


def story_items(items: list[dict]) -> list[dict]:
    return [i for i in items if not NOT_STORY.search(i.get("spoken", i["text"]))]


# ---------- 3: snap boxes to balloons ----------

def snap_boxes(image: Path, items: list[dict]) -> None:
    """Grow each box to the light connected region (the balloon) around it.

    The vision model reads text well but boxes short balloons tightly. Balloon interiors are
    light and closed by a dark outline, so the light component under the box is the balloon.
    A region is refused when it swallows another item (touching balloons) or is far too big
    (a balloon open to the gutter); the model box is then padded instead.
    """
    from PIL import Image
    from scipy import ndimage

    rgb = np.asarray(Image.open(image).convert("RGB")).astype(np.int16)
    h, w, _ = rgb.shape
    labels, _ = ndimage.label(rgb.min(axis=2) > 150)
    area = lambda b: max(1, (b[2] - b[0]) * (b[3] - b[1]))
    boxes = [[int(x1 * w / 1000), int(y1 * h / 1000), int(x2 * w / 1000), int(y2 * h / 1000)]
             for x1, y1, x2, y2 in (i["bbox_2d"] for i in items)]
    centres = [((b[0] + b[2]) / 2, (b[1] + b[3]) / 2) for b in boxes]
    pad = int(0.03 * w)
    for index, (item, box) in enumerate(zip(items, boxes)):
        item["box_px"] = box
        if item["kind"] == "sfx":
            continue
        padded = [max(0, box[0] - pad), max(0, box[1] - pad), min(w, box[2] + pad), min(h, box[3] + pad)]
        region = labels[box[1]:box[3], box[0]:box[2]]
        ids, counts = np.unique(region[region > 0], return_counts=True)
        grown = None
        if len(ids):
            ys, xs = np.nonzero(labels == ids[counts.argmax()])
            grown = [min(box[0], int(xs.min())), min(box[1], int(ys.min())), max(box[2], int(xs.max())), max(box[3], int(ys.max()))]
            swallows = any(grown[0] <= cx <= grown[2] and grown[1] <= cy <= grown[3]
                           for other, (cx, cy) in enumerate(centres) if other != index)
            if swallows or area(grown) > max(6 * area(box), 0.02 * w * h) or area(grown) > 0.15 * w * h:
                grown = None
        item["box_px"] = grown or padded


# ---------- 4: voice ----------

_pipeline = None


def speak(text: str) -> np.ndarray:
    global _pipeline
    if _pipeline is None:
        from kokoro import KPipeline
        _pipeline = KPipeline(lang_code=VOICE["lang"], device="cpu")
    chunks = [r.audio.detach().cpu().numpy() for r in _pipeline(text, voice=VOICE["voice"], speed=VOICE["speed"]) if r.audio is not None]
    return np.concatenate(chunks).astype("float32") if chunks else np.zeros(1, "float32")


def silence(seconds: float) -> np.ndarray:
    return np.zeros(int(SAMPLE_RATE * seconds), "float32")


def to_ogg(audio: np.ndarray, path: Path) -> bytes:
    if not path.exists():
        subprocess.run(
            ["ffmpeg", "-v", "error", "-y", "-f", "f32le", "-ar", str(SAMPLE_RATE), "-ac", "1", "-i", "pipe:0",
             "-af", LOUDNESS, "-ar", str(SAMPLE_RATE), "-c:a", "libvorbis", "-q:a", "4", str(path)],
            input=audio.tobytes(), check=True,
        )
    return path.read_bytes()


def voice_page(stem: str, items: list[dict], audio_dir: Path) -> tuple[list[bytes], bytes]:
    """Voice one page: a clip per item plus the whole page joined with gaps. Cached by spoken text."""
    import hashlib

    key = lambda text: hashlib.sha1(text.encode()).hexdigest()[:10]
    spoken = [item.get("spoken", item["text"]) for item in items]
    paths = [audio_dir / f"{stem}_{key(text)}.ogg" for text in spoken]
    page_path = audio_dir / f"{stem}_page_{key(chr(30).join(spoken))}.ogg"
    if page_path.exists() and all(p.exists() for p in paths):
        return [p.read_bytes() for p in paths], page_path.read_bytes()
    parts, clips = [silence(PAGE_LEAD)], []
    for item, path in zip(items, paths):
        clip = speak(item.get("spoken", item["text"]))
        clips.append(to_ogg(clip, path))
        parts += [clip, silence(ITEM_GAP)]
    return clips, to_ogg(np.concatenate(parts), page_path)


# ---------- 5: pdf ----------

def sound_action(pdf, data: bytes):
    import pikepdf
    stream = pikepdf.Stream(pdf, data)
    # /R /C /B /E describe raw samples for spec viewers; Okular passes the bytes to QMediaPlayer as a file.
    stream.Type = pikepdf.Name.Sound
    stream.R, stream.C, stream.B, stream.E = SAMPLE_RATE, 1, 16, pikepdf.Name.Signed
    # Mix false: a new sound stops the one playing, so turning the page cuts the old page off.
    return pdf.make_indirect(pikepdf.Dictionary(Type=pikepdf.Name.Action, S=pikepdf.Name.Sound, Sound=stream,
                                                Volume=1.0, Synchronous=False, Repeat=False, Mix=False))


def build_pdf(images: list[Path], pages: list[list[dict]], voices: list, out: Path) -> None:
    import pikepdf
    import pymupdf
    from PIL import Image

    doc = pymupdf.open()
    for image in images:
        w, h = Image.open(image).size
        doc.new_page(width=w, height=h).insert_image(pymupdf.Rect(0, 0, w, h), filename=str(image))
    staging = out.with_suffix(".images.pdf")
    doc.save(staging, deflate=True)

    pdf = pikepdf.open(staging)
    for page, items, voice in zip(pdf.pages, pages, voices):
        clips, page_audio = voice.result()
        height = float(page.mediabox[3])
        annots = pikepdf.Array()
        for item, clip in zip(items, clips):
            x1, y1, x2, y2 = item["box_px"]
            annots.append(pdf.make_indirect(pikepdf.Dictionary(
                Type=pikepdf.Name.Annot, Subtype=pikepdf.Name.Link,
                Rect=[x1, height - y2, x2, height - y1], Border=[0, 0, 0],
                A=sound_action(pdf, clip),
            )))
        # Every page gets an opening sound, even a silent one, so an old page never talks over a wordless one.
        page.obj.AA = pikepdf.Dictionary(O=sound_action(pdf, page_audio))
        if len(annots):
            page.obj.Annots = annots
    # Write beside and rename, so the deploy watcher never ships a half-written book.
    partial = out.with_suffix(".partial")
    pdf.save(partial)
    partial.replace(out)
    staging.unlink()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("source", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--pages", help="e.g. 20-22 (1-based, inclusive)")
    parser.add_argument("--model", default="qwen3.5:4b")
    args = parser.parse_args()

    pages = None
    if args.pages:
        a, _, b = args.pages.partition("-")
        pages = range(int(a), int(b or a) + 1)
    work = ROOT / "work" / args.source.stem
    (work / "text").mkdir(parents=True, exist_ok=True)
    (work / "audio").mkdir(parents=True, exist_ok=True)

    images = page_images(args.source, work, pages)
    texts, voices = [], []
    # The GPU reads page n+1 while the CPU voices page n.
    story_started = pages is not None and pages.start > 1
    with ThreadPoolExecutor(max_workers=1) as voicer:
        for image in images:
            items = story_items(read_page(args.model, image, work / "text" / f"{image.stem}.json"))
            # Cover, credits and indicia come before the first balloon; those pages stay silent.
            story_started = story_started or any(i["kind"] in ("speech", "thought") for i in items)
            items = items if story_started else []
            snap_boxes(image, items)
            texts.append(items)
            voices.append(voicer.submit(voice_page, image.stem, items, work / "audio"))
        build_pdf(images, texts, voices, args.out)
    print(args.out)


if __name__ == "__main__":
    main()
