"""ocr.image with the real Tesseract (English and Hindi) on pictures drawn with Pillow."""
from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from PIL import Image, ImageDraw, ImageFont

from ff.tools.ocr import OcrTools
from ff.tools.spec import ToolError

FONT = Path("/usr/share/fonts/truetype/freefont/FreeSans.ttf")
needs_tesseract = pytest.mark.skipif(shutil.which("tesseract") is None, reason="Tesseract is not installed")


def _picture(path: Path, lines: list[str], size: int = 44, lang: str | None = None) -> Path:
    font = ImageFont.truetype(str(FONT), size)
    img = Image.new("RGB", (1400, 120 + 90 * len(lines)), "white")
    draw = ImageDraw.Draw(img)
    for i, text in enumerate(lines):
        draw.text((60, 50 + 90 * i), text, fill="black", font=font, **({"language": lang} if lang else {}))
    img.save(path)
    return path


@pytest.fixture
def ocr(ws, scratch):
    return OcrTools(ws, scratch=scratch)


@needs_tesseract
@pytest.mark.skipif(not FONT.is_file(), reason="FreeSans font not found")
def test_english_bill(ocr, ws, ctx):
    _picture(ws / "bill.png", ["INVOICE 2026", "Rice 25 kg 1450", "Total 2380"])
    out = ocr.ocr(ctx, "bill.png", "eng")
    assert [line["text"] for line in out["lines"]] == ["INVOICE 2026", "Rice 25 kg 1450", "Total 2380"]
    assert out["mean_confidence"] > 80 and out["note"] == "" and out["engine"].startswith("tesseract 5")
    x, _, w, h = out["lines"][0]["bbox"]
    assert 40 <= x <= 80 and w > 200 and h > 20


@needs_tesseract
@pytest.mark.skipif(not FONT.is_file(), reason="FreeSans (with Devanagari) not found")
def test_hindi_text(ocr, ws, ctx):
    _picture(ws / "hindi.png", ["भारत नगर", "कमल"], size=60, lang="hi")
    out = ocr.ocr(ctx, "hindi.png", "hin")
    text = out["text"].replace(" ", "")
    assert "भारत" in text and "नगर" in text and "कमल" in text


@needs_tesseract
@pytest.mark.skipif(not FONT.is_file(), reason="FreeSans font not found")
def test_small_picture_is_upscaled_and_boxes_are_in_original_pixels(ocr, ws, ctx):
    font = ImageFont.truetype(str(FONT), 22)
    img = Image.new("L", (360, 60), 255)
    ImageDraw.Draw(img).text((10, 15), "Paid 500 rupees", fill=0, font=font)
    img.save(ws / "small.png")
    out = ocr.ocr(ctx, "small.png", "eng")
    assert out["upscaled"] and "Paid 500 rupees" in out["text"]
    x, y, w, h = out["lines"][0]["bbox"]
    assert x + w <= 360 and y + h <= 60


@needs_tesseract
def test_blank_picture(ocr, ws, ctx):
    Image.new("RGB", (800, 800), "white").save(ws / "blank.jpg")
    out = ocr.ocr(ctx, "blank.jpg", "eng")
    assert out["text"] == "" and out["lines"] == [] and "no text" in out["note"]


def test_refuses_non_images(ocr, ws, ctx):
    (ws / "fake.png").write_text("this is not a picture")
    with pytest.raises(ToolError, match="not a readable image"):
        ocr.ocr(ctx, "fake.png")
    (ws / "doc.pdf").write_bytes(b"%PDF-1.4")
    with pytest.raises(ToolError, match="not a picture"):
        ocr.ocr(ctx, "doc.pdf")
    with pytest.raises(ToolError, match="lang must be"):
        ocr.ocr(ctx, "fake.png", "fra")
    with pytest.raises(ToolError):
        ocr.ocr(ctx, "../../etc/hosts.png")


def test_refuses_huge_pictures(ocr, ws, ctx, monkeypatch):
    Image.new("L", (3000, 3000), 255).save(ws / "big.png")
    monkeypatch.setattr("ff.tools.ocr.MAX_PIXELS", 1_000_000)
    with pytest.raises(ToolError, match="megapixels"):
        ocr.ocr(ctx, "big.png")


def test_missing_tesseract(ws, ctx):
    Image.new("RGB", (10, 10)).save(ws / "x.png")
    tools = OcrTools(ws, tesseract_cmd=str(ws / "no-such-tesseract"))
    ok, reason = tools.available()
    assert not ok and "not installed" in reason
    with pytest.raises(ToolError, match="Tesseract OCR is not installed"):
        tools.ocr(ctx, "x.png", "eng")


@needs_tesseract
def test_missing_language(ocr, ws, ctx, monkeypatch):
    Image.new("RGB", (10, 10)).save(ws / "x.png")
    monkeypatch.setattr(OcrTools, "languages", lambda self: {"eng", "osd"})
    with pytest.raises(ToolError, match="tesseract-ocr-hin"):
        ocr.ocr(ctx, "x.png", "eng+hin")


def test_spec(ocr):
    spec = ocr.specs()[0]
    assert spec.name == "ocr.image" and spec.tier == "T0" and spec.input_schema["properties"]["lang"]["enum"] == [
        "eng", "hin", "eng+hin"]
