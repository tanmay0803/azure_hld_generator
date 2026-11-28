"""Load the bundled, unmodified Microsoft Azure icons for local rendering."""

from functools import lru_cache
from io import BytesIO
from pathlib import Path

from PIL import Image
import resvg_py


ICON_ROOT = Path(__file__).resolve().parents[1] / "assets" / "azure_icons"


@lru_cache(maxsize=32)
def azure_icon(name: str) -> Image.Image:
    path = ICON_ROOT / f"{name}.svg"
    if not path.is_file():
        raise FileNotFoundError(f"Official Azure icon is missing: {path}")
    data = resvg_py.svg_to_bytes(svg_path=str(path), width=128)
    icon = Image.open(BytesIO(data)).convert("RGBA")
    icon.thumbnail((96, 96), Image.Resampling.LANCZOS)
    return icon
