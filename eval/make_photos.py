"""Make photo-like copies of the PDF reports to test the scan/photo path.

A grower often uploads a phone photo instead of the PDF. These copies are
rendered at phone-camera resolution, slightly rotated, blurred and saved as
JPEG, so they have no text layer and must go through OCR.

    python eval/make_photos.py data/reports/penn_state_tree_fruit.pdf data/photos/
"""
from __future__ import annotations

import sys
from pathlib import Path

import pypdfium2
from PIL import ImageFilter


def make(pdf_path: str, out_dir: str, page: int = 0, dpi: int = 200, angle: float = 0.4) -> Path:
    pdf = pypdfium2.PdfDocument(pdf_path)
    img = pdf[page].render(scale=dpi / 72).to_pil().convert("RGB")
    img = img.rotate(angle, expand=True, fillcolor=(236, 233, 226))
    img = img.filter(ImageFilter.GaussianBlur(0.7))
    out = Path(out_dir) / f"{Path(pdf_path).stem}_photo.jpg"
    out.parent.mkdir(parents=True, exist_ok=True)
    img.save(out, quality=70)
    return out


if __name__ == "__main__":
    print(make(sys.argv[1], sys.argv[2]))
