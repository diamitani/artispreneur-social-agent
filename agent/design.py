"""Branded image cards (Pillow). Matches the Art Means Business landing page:
obsidian / editorial cream / gold / crimson, Playfair Display + Inter."""
from __future__ import annotations
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont, ImageFilter

ROOT = Path(__file__).resolve().parent.parent
FONTS = ROOT / "assets" / "fonts"
LOGO = ROOT / "assets" / "brand" / "logo-knockout.png"


def _font(name: str, size: int, weight: str) -> ImageFont.FreeTypeFont:
    f = ImageFont.truetype(str(FONTS / name), size)
    try:
        f.set_variation_by_name(weight)
    except Exception:
        pass
    return f


def serif(size, weight="ExtraBold"):
    return _font("PlayfairDisplay.ttf", size, weight)


def sans(size, weight="Bold"):
    return _font("Inter.ttf", size, weight)


def wrap(draw, text, font, max_w):
    words, lines, cur = text.split(), [], ""
    for w in words:
        t = (cur + " " + w).strip()
        if draw.textlength(t, font=font) <= max_w:
            cur = t
        else:
            if cur:
                lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)
    return lines


def fit_text(draw, text, maker, max_w, max_h, start, minimum, spacing=1.12):
    size = start
    while size >= minimum:
        f = maker(size)
        lines = wrap(draw, text, f, max_w)
        h = int(len(lines) * size * spacing)
        if h <= max_h:
            return f, lines, size
        size -= 4
    f = maker(minimum)
    return f, wrap(draw, text, f, max_w), minimum


def _base(w, h, brand):
    im = Image.new("RGB", (w, h), brand["bg"])
    # soft gold wash on obsidian, from the landing-page gold (not the old warm-brown tint)
    mask = Image.new("L", (w, h), 0)
    ImageDraw.Draw(mask).ellipse([-w * 0.3, h * 0.45, w * 1.3, h * 1.5], fill=110)
    mask = mask.filter(ImageFilter.GaussianBlur(w // 6))
    im.paste(Image.new("RGB", (w, h), brand.get("glow", "#3A2A08")), (0, 0), mask)
    return im


def _logo(im, size, xy):
    lg = Image.open(LOGO).convert("RGBA").resize((size, size), Image.LANCZOS)
    im.paste(lg, xy, lg)


def card(path: Path, w: int, h: int, brand: dict, kicker: str, headline: str, body: str = "",
         footer: str = "", gold_words: int = 0, page: str = "") -> Path:
    """One branded slide. kicker = small gold label, headline = big serif, body = Inter paragraph."""
    im = _base(w, h, brand)
    d = ImageDraw.Draw(im)
    pad = int(w * 0.085)
    max_w = w - 2 * pad
    _logo(im, int(w * 0.11), (pad, int(h * 0.05)))
    if page:
        f = sans(int(w * 0.026), "SemiBold")
        d.text((w - pad, int(h * 0.05) + int(w * 0.04)), page, font=f, fill=brand.get("gold_light", brand["gold"]), anchor="ra")
    top = int(h * 0.22) if h > w * 1.5 else int(h * 0.2)
    kf = sans(int(w * 0.03), "ExtraBold")
    d.text((pad, top), kicker.upper(), font=kf, fill=brand.get("gold_light", brand["gold"]))
    y = top + int(w * 0.07)
    head_h = int(h * (0.42 if body else 0.55))
    hf, lines, size = fit_text(d, headline, lambda s: serif(s), max_w, head_h, int(w * 0.105), int(w * 0.05), 1.08)
    count = 0
    for ln in lines:
        x = pad
        for word in ln.split():
            col = brand.get("gold_light", brand["gold"]) if count < gold_words else brand["cream"]
            d.text((x, y), word, font=hf, fill=col)
            x += d.textlength(word + " ", font=hf)
            count += 1
        y += int(size * 1.08)
    y += int(w * 0.03)
    d.rectangle([pad, y, pad + int(w * 0.13), y + 4], fill=brand["gold"])
    y += int(w * 0.06)
    if body:
        bf, blines, bsize = fit_text(d, body, lambda s: sans(s, "Medium"), max_w, int(h * 0.88) - y - int(h * 0.1),
                                     int(w * 0.043), int(w * 0.03), 1.35)
        for ln in blines:
            d.text((pad, y), ln, font=bf, fill=brand["cream"])
            y += int(bsize * 1.35)
    if footer:
        ff = sans(int(w * 0.03), "SemiBold")
        d.text((pad, int(h * 0.93)), footer, font=ff, fill=brand["gold"], anchor="ls")
    path.parent.mkdir(parents=True, exist_ok=True)
    im.save(path, quality=92)
    return path


def end_card(path: Path, w: int, h: int, brand: dict, url: str, line: str = "") -> Path:
    im = _base(w, h, brand)
    d = ImageDraw.Draw(im)
    s = int(w * 0.36)
    _logo(im, s, ((w - s) // 2, int(h * 0.30)))
    y = int(h * 0.30) + s + int(w * 0.05)
    d.rectangle([w // 2 - 60, y, w // 2 + 60, y + 3], fill=brand["gold"])
    y += int(w * 0.05)
    d.text((w // 2, y), brand.get("tagline", ""), font=serif(int(w * 0.05), "Bold"), fill=brand["gold"], anchor="ma")
    y += int(w * 0.09)
    if line:
        lf, lines, size = fit_text(d, line, lambda s_: sans(s_, "SemiBold"), int(w * 0.8), int(h * 0.12), int(w * 0.042), int(w * 0.03), 1.3)
        for ln in lines:
            d.text((w // 2, y), ln, font=lf, fill=brand["cream"], anchor="ma")
            y += int(size * 1.3)
        y += int(w * 0.02)
    d.text((w // 2, y), url, font=sans(int(w * 0.036), "Medium"), fill=brand["cream"], anchor="ma")
    path.parent.mkdir(parents=True, exist_ok=True)
    im.save(path, quality=92)
    return path


def contact_sheet(items: list[tuple[str, Path]], out: Path, thumb_h: int = 640) -> Path:
    """items = [(label, image_path)], laid out in one row with labels."""
    thumbs = []
    for label, p in items:
        im = Image.open(p).convert("RGB")
        r = thumb_h / im.height
        thumbs.append((label, im.resize((int(im.width * r), thumb_h), Image.LANCZOS)))
    gap, lab = 24, 70
    W = sum(t.width for _, t in thumbs) + gap * (len(thumbs) + 1)
    H = thumb_h + lab + gap * 2
    sheet = Image.new("RGB", (W, H), "#111111")
    d = ImageDraw.Draw(sheet)
    x = gap
    for label, t in thumbs:
        sheet.paste(t, (x, gap + lab))
        f = sans(18, "SemiBold")
        yy = gap
        for ln in wrap(d, label, f, t.width)[:3]:
            d.text((x, yy), ln, font=f, fill="#FAF9F6")
            yy += 22
        x += t.width + gap
    sheet.save(out)
    return out
