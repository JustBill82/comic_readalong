# Comic Read-Along

Turns a comic (`.cbz` archive or folder of page images) into a single portable PDF that [Okular](https://okular.kde.org/) reads aloud by itself. No Okular plugin or background service is required on the reading device—all OCR, balloon detection, and speech synthesis happen offline during authoring.

```bash
python3 build.py COMIC.cbz out/COMIC.pdf [--pages 1-10] [--model qwen3.5:4b]
okular --presentation out/COMIC.pdf     # each page reads itself when opened; clicking a balloon replays it
```

## Requirements

- Python 3.11+ (`pip install -e .` or `uv sync`)
- `ffmpeg` (for OGG Vorbis encoding & `-16 LUFS` loudness normalization)
- [Ollama](https://ollama.com/) running locally with a vision model (default: `ollama pull qwen3.5:4b`)
- [Okular](https://okular.kde.org/) (with QtMultimedia's FFmpeg backend) to play the resulting read-along PDF

## How it works

1. **Read the page.** `extract.py` sends each page (scaled to 1280 px wide) to `qwen3.5:4b` via local Ollama, returning every speech balloon, thought bubble, caption, sign, and sound effect in English comic reading order with a `0–1000` bounding box.
2. **Tidy the text.** A text-only pass rewrites ALL CAPS comic lettering into natural sentence case while keeping character names capitalized. If the model alters any word rather than casing, it falls back safely to `sentence_case()` so Kokoro never spells short all-caps words letter by letter.
3. **Snap boxes to balloons.** `snap_boxes()` grows each model box into its enclosing light connected region (the speech balloon). A grown box is rejected if it swallows another item's center (touching balloons) or grows too large (open gutters), falling back to a padded box.
4. **Synthesize speech.** [Kokoro-82M](https://huggingface.co/hexgrad/Kokoro-82M) (`af_heart`, speed `0.9`) voices each balloon and the full page on CPU while the GPU reads page *n+1*. (Matches the voice profile in [`minecraft_literacy`](https://github.com/JustBill82/minecraft_literacy).)
5. **Bake the PDF.** Each comic page image gets:
   - a page-open Sound action (`/AA /O`) that reads the whole page;
   - an invisible Link annotation over each balloon whose Sound action replays that balloon on click.

   Sounds are embedded OGG Vorbis streams (`Mix=false` so turning a page or clicking a balloon cleanly stops the previous clip). Front matter before the first speech/thought balloon stays silent, and later items matching `NOT_STORY` (ISBN, copyright, credits) are dropped. Everything caches under `work/<comic>/` (`text/*.json`, `audio/*.ogg`) so reruns are cheap.

## Okular behavior notes (checked in Okular 26.08 source)

- **Page-open actions run in presentation mode** (`part/presentationwidget.cpp`), which also gives young readers a clean, distraction-free full-screen view with arrow-key or click page turns.
- **Balloon sound links work in every mode** (`Document::processAction` → `AudioPlayer` via QtMultimedia).
- **D-Bus fallback:** `org.kde.okular-<pid>` `/okular` exposes `currentPage()`, `goToPage()`, and `slotNextPage()` if a companion viewer/highlighter is ever added.
- Okular's built-in *Speak page* relies on `speech-dispatcher` over a PDF text layer, which loses comic reading order and sounds robotic compared to baked audio.

## Model & voice notes

| Job | Default | Notes / alternatives |
|---|---|---|
| Page reading | `qwen3.5:4b` (Ollama) | Strong reading order and balloon transcription including SFX; tight short-balloon boxes are corrected by `snap_boxes()`. |
| Voice | Kokoro-82M `af_heart` 0.9 | Fully offline on CPU. Drop-in cloud/expressive alternatives include Inworld 1.5 Max, Chatterbox Turbo, Orpheus 3B, or Qwen3-TTS. |

## Optional remote deploy

`deploy.sh` copies finished PDFs from `out/` to a Linux PC over SSH and creates per-book `.desktop` app-grid launchers (using the comic cover as the icon) that open straight into Okular presentation mode:

```bash
export COMIC_REMOTE_HOST="reader@192.168.1.50"
export COMIC_REMOTE_DEST="/home/reader/Documents/Comics"
./deploy.sh        # or ./deploy.sh -n for a dry run
```

## Tests

```bash
python3 -m unittest discover -s tests -v
```

## Attribution & License

- **License:** [MIT](LICENSE)
- Built on [Ollama](https://ollama.com/), [Kokoro-82M](https://huggingface.co/hexgrad/Kokoro-82M), [PyMuPDF](https://pymupdf.readthedocs.io/), [pikepdf](https://pikepdf.readthedocs.io/), [SciPy](https://scipy.org/), [Pillow](https://python-pillow.org/), [FFmpeg](https://ffmpeg.org/), and [KDE Okular](https://okular.kde.org/).
