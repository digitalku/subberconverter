#!/usr/bin/python3
"""Render every icon from the two SVGs in data/icons.

Writes the PNGs the Flatpak installs into data/icons/hicolor, and the whole
icon pack into SubberConverter-icon-pack/. Run it after editing an SVG. Needs
python3-gi, librsvg's GObject introspection or GdkPixbuf loader, and Pillow.
"""

import io
import shutil
from pathlib import Path

import gi

gi.require_version("GdkPixbuf", "2.0")
from gi.repository import GdkPixbuf, Gio, GLib  # noqa: E402
from PIL import Image  # noqa: E402

APP = "com.digitalku.subberconverter"
ROOT = Path(__file__).resolve().parent.parent
ICONS = ROOT / "data" / "icons"
MASTER = ICONS / "hicolor" / "scalable" / "apps" / f"{APP}.svg"
SMALL = ICONS / "subberconverter-small.svg"
SYMBOLIC = ICONS / "hicolor" / "symbolic" / "apps" / f"{APP}-symbolic.svg"
PACK = ROOT / "SubberConverter-icon-pack"
LINUX_SIZES = (16, 24, 32, 48, 64, 128, 256, 512)


def render_text(svg: str, size: int) -> Image.Image:
    # The size is set in the SVG, so it is drawn at that size and never scaled.
    svg = svg.replace('width="128" height="128"', f'width="{size}" height="{size}"', 1)
    stream = Gio.MemoryInputStream.new_from_bytes(GLib.Bytes.new(svg.encode()))
    ok, data = GdkPixbuf.Pixbuf.new_from_stream(stream, None).save_to_bufferv("png", [], [])
    image = Image.open(io.BytesIO(data)).convert("RGBA")
    assert ok and image.size == (size, size), image.size
    return image


def render(size: int) -> Image.Image:
    return render_text((SMALL if size <= 32 else MASTER).read_text(), size)


def save(image: Image.Image, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    image.save(path, optimize=True)


def main() -> None:
    images = {s: render(s) for s in (*LINUX_SIZES, 192, 1024)}
    for s in LINUX_SIZES:
        for base in (ICONS / "hicolor", PACK / "linux" / "hicolor"):
            save(images[s], base / f"{s}x{s}" / "apps" / f"{APP}.png")
    for source, target in ((MASTER, "svg/subberconverter.svg"), (SMALL, "svg/subberconverter-small.svg"),
                           (SYMBOLIC, "svg/subberconverter-symbolic.svg"),
                           (MASTER, f"linux/hicolor/scalable/apps/{APP}.svg"),
                           (SYMBOLIC, f"linux/hicolor/symbolic/apps/{APP}-symbolic.svg")):
        (PACK / target).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, PACK / target)
    for s in (*LINUX_SIZES, 1024):
        save(images[s], PACK / "png" / f"subberconverter-{s}.png")

    def ico(path: Path, sizes: tuple[int, ...]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        images[sizes[-1]].save(path, sizes=[(s, s) for s in sizes], append_images=[images[s] for s in sizes[:-1]])

    ico(PACK / "windows" / "subberconverter.ico", (16, 24, 32, 48, 64, 128, 256))
    ico(PACK / "web" / "favicon.ico", (16, 32, 48))
    (PACK / "macos").mkdir(parents=True, exist_ok=True)
    images[1024].save(PACK / "macos" / "subberconverter.icns",
                      append_images=[images[s] for s in (16, 32, 64, 128, 256, 512)])

    save(images[32], PACK / "web" / "favicon-32.png")
    save(images[192], PACK / "web" / "icon-192.png")
    save(images[512], PACK / "web" / "icon-512.png")
    # iOS rounds the corners itself and paints transparency black: fill the square.
    square = MASTER.read_text().replace('<rect x="12" y="12" width="104" height="100" rx="20" fill="url(#g)"/>',
                                        '<rect width="128" height="128" fill="url(#g)"/>')
    assert square != MASTER.read_text()
    save(render_text(square, 180).convert("RGB"), PACK / "web" / "apple-touch-icon.png")

    sizes = (256, 128, 64, 48, 32, 24, 16)
    preview = Image.new("RGB", (sum(sizes) + 24 * (len(sizes) + 1), 2 * 304), "#fafafa")
    preview.paste("#242424", (0, 304, preview.width, 608))
    for top in (0, 304):
        x = 24
        for s in sizes:
            preview.paste(images[s], (x, top + (304 - s) // 2), images[s])
            x += s + 24
    save(preview, PACK / "preview.png")


if __name__ == "__main__":
    main()
