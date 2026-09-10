"""Brand image rendering helpers shared by the desktop UI."""

from __future__ import annotations

from PIL import Image

SIDEBAR_LOGO_RIGHT_MARGIN = 8
SIDEBAR_LOGO_BOTTOM_MARGIN = 6


def render_sidebar_logo(
    source: Image.Image,
    *,
    available_width: int,
    available_height: int,
    right_margin: int = SIDEBAR_LOGO_RIGHT_MARGIN,
    bottom_margin: int = SIDEBAR_LOGO_BOTTOM_MARGIN,
) -> Image.Image:
    """Fit visible logo content into a transparent sidebar-sized canvas."""

    if available_width <= right_margin or available_height <= bottom_margin:
        raise ValueError("logo container is too small for its safety margins")
    if right_margin < 0 or bottom_margin < 0:
        raise ValueError("logo safety margins must be non-negative")

    rgba_source = source.convert("RGBA")
    alpha_bounds = rgba_source.getchannel("A").getbbox()
    if alpha_bounds is None:
        raise ValueError("logo source has no visible pixels")

    visible_logo = rgba_source.crop(alpha_bounds)
    max_width = available_width - right_margin
    max_height = available_height - bottom_margin
    scale = min(max_width / visible_logo.width, max_height / visible_logo.height)
    scaled_size = (
        max(1, min(max_width, round(visible_logo.width * scale))),
        max(1, min(max_height, round(visible_logo.height * scale))),
    )
    resized_logo = visible_logo.resize(scaled_size, Image.Resampling.LANCZOS)

    canvas = Image.new("RGBA", (available_width, available_height), (0, 0, 0, 0))
    canvas.alpha_composite(resized_logo, (0, 0))
    return canvas
