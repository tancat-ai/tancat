#!/usr/bin/env python3
"""Build the two demo loops the landing page shows in its hero tabs (t-1557).

The page used to show two stills behind "Product UI" / "Noir Art". The owner asked
for motion that shows the product working. **No live model runs when this page is
built**, so nothing here records a run: these loops are made from captures that
already exist in the repository, and the page says so in the caption above them.

- ``landing/demo_ui.gif`` - three real captures of the Streamlit UI, in the order a
  buyer meets them: write the story, read the generated tests, read the evidence.
- ``landing/demo_cli.gif`` - one real ``tancat run`` capture, shown twice: the
  pipeline log, then the summary at the bottom of the same capture.

Sources (all committed, all real captures):
    landing/streamlit_real_1280x820.png
    docs/user/assets/streamlit-test-generator.png
    docs/user/assets/streamlit-evidence.png
    landing/cli_run.png

Run after any of those change:
    python scripts/maintenance/make_demo_gifs.py

The outputs are plain GIFs so they animate without JavaScript. They are not in the
landing asset manifest (that guard tracks rendered pages, not these), so this
script is the provenance: the commit that changes a source should re-run it.
"""

from __future__ import annotations

from pathlib import Path

from PIL import Image

REPO_ROOT = Path(__file__).resolve().parents[2]
LANDING = REPO_ROOT / "landing"
DOCS_ASSETS = REPO_ROOT / "docs" / "user" / "assets"

#: The page background, so letterboxing is invisible against the card.
BACKDROP = (2, 6, 23)
UI_CANVAS = (1280, 820)
CLI_CANVAS = (1200, 640)
FRAME_MS = 2600


def _fit(image: Image.Image, box: tuple[int, int]) -> Image.Image:
    """Scale to fit inside *box*, keeping the aspect ratio."""
    scale = min(box[0] / image.width, box[1] / image.height)
    return image.resize((round(image.width * scale), round(image.height * scale)), Image.LANCZOS)


def _centre(image: Image.Image, canvas_size: tuple[int, int]) -> Image.Image:
    canvas = Image.new("RGB", canvas_size, BACKDROP)
    canvas.paste(image, ((canvas.width - image.width) // 2, (canvas.height - image.height) // 2))
    return canvas


def _frames(paths: list[Path], canvas_size: tuple[int, int]) -> list[Image.Image]:
    out: list[Image.Image] = []
    for path in paths:
        with Image.open(path) as handle:
            out.append(_centre(_fit(handle.convert("RGB"), canvas_size), canvas_size))
    return out


def _write(frames: list[Image.Image], target: Path) -> None:
    frames[0].save(
        target,
        save_all=True,
        append_images=frames[1:],
        duration=FRAME_MS,
        loop=0,
        optimize=True,
        disposal=1,
    )
    print(f"wrote {target.relative_to(REPO_ROOT)}: {len(frames)} frames, {target.stat().st_size // 1024} KB")


def main() -> None:
    ui = _frames(
        [
            LANDING / "streamlit_real_1280x820.png",
            DOCS_ASSETS / "streamlit-test-generator.png",
            DOCS_ASSETS / "streamlit-evidence.png",
        ],
        UI_CANVAS,
    )
    _write(ui, LANDING / "demo_ui.gif")

    with Image.open(LANDING / "cli_run.png") as handle:
        full = handle.convert("RGB")
    # The summary sits in the bottom third of a real run's console.
    summary = full.crop((0, int(full.height * 0.55), full.width, full.height))
    cli = [
        _centre(_fit(full, CLI_CANVAS), CLI_CANVAS),
        _centre(_fit(summary, CLI_CANVAS), CLI_CANVAS),
    ]
    _write(cli, LANDING / "demo_cli.gif")


if __name__ == "__main__":
    main()
