"""Ask a local vision model for a comic page's lettering, in reading order, with boxes.

Usage: python extract.py MODEL IMAGE [IMAGE ...]  -> prints one JSON object per page.
"""

import base64
import json
import sys
import time
import urllib.error
import urllib.request

OLLAMA = "http://127.0.0.1:11434/api/chat"

PROMPT = """You are transcribing a comic page so it can be read aloud to a young child.
List every piece of lettering on the page in natural English comic reading order:
panels left-to-right then top-to-bottom, and within a panel the balloons left-to-right, top-to-bottom.
Merge the lines of one balloon into one string. Write a sound effect made of one repeated letter or word
short (at most 8 letters, e.g. "Sssss" or "Ha ha ha"), never the full run. Fix line-break hyphenation. Keep the author's words exactly.
For each item give:
  "kind": "speech" | "thought" | "caption" | "sfx" | "sign"
  "text": the words, in normal sentence case (not ALL CAPS)
  "bbox_2d": [x1, y1, x2, y2] of the balloon or lettering, in 0-1000 coordinates relative to the page
  "speaker": a short guess of who is talking ("narrator" for captions, "" if unknown)
Answer with only a JSON object {"items": [...]}."""


SCHEMA = {
    "type": "object",
    "properties": {"items": {"type": "array", "items": {
        "type": "object",
        "properties": {
            "kind": {"type": "string", "enum": ["speech", "thought", "caption", "sfx", "sign"]},
            "text": {"type": "string"},
            "bbox_2d": {"type": "array", "items": {"type": "integer"}, "minItems": 4, "maxItems": 4},
            "speaker": {"type": "string"},
        },
        "required": ["kind", "text", "bbox_2d", "speaker"],
    }}},
    "required": ["items"],
}


MAX_WIDTH = 1280  # image prefill dominates; balloons read as well at 1280 px as at 1800


def ask(model: str, image_path: str) -> tuple[list, float]:
    """Read one page. Repeated lettering (a creeper's SSSSSS…) can send the model into a loop,
    so a failure is retried at a smaller size, which changes the image tokens and breaks the loop
    more reliably than temperature does. A page that fails every size comes back empty."""
    start = time.time()
    for width, temperature in ((MAX_WIDTH, 0), (1024, 0.4), (768, 0.6)):
        try:
            return _ask(model, image_path, temperature, width), time.time() - start
        except (RuntimeError, json.JSONDecodeError, KeyError) as error:
            print(f"  {image_path}: {str(error)[:120]} (width {width})", file=sys.stderr)
    return [], time.time() - start


def _ask(model: str, image_path: str, temperature: float, width: int = MAX_WIDTH) -> list:
    import io

    from PIL import Image

    page = Image.open(image_path).convert("RGB")
    if page.width > width:
        page = page.resize((width, round(page.height * width / page.width)), Image.LANCZOS)
    buffer = io.BytesIO()
    page.save(buffer, "JPEG", quality=90)
    image = base64.b64encode(buffer.getvalue()).decode()
    body = {
        "model": model,
        "messages": [{"role": "user", "content": PROMPT, "images": [image]}],
        "stream": False,
        "think": False,
        "format": SCHEMA,
        "options": {"temperature": temperature, "num_ctx": 16384, "num_predict": 3000},
    }
    request = urllib.request.Request(OLLAMA, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=600) as response:
            content = json.load(response)["message"]["content"]
    except urllib.error.HTTPError as error:
        raise RuntimeError(f"{model}: {error.read().decode()[:500]}") from error
    return json.loads(content)["items"]


if __name__ == "__main__":
    model = sys.argv[1]
    for path in sys.argv[2:]:
        items, seconds = ask(model, path)
        print(json.dumps({"model": model, "page": path, "seconds": round(seconds, 1), "items": items}))
