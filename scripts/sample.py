"""Draw a deterministic 800 × 480 PNG fixture for offline and AWS checks."""

import io

from PIL import Image, ImageDraw


def make_sample():
    # Draw at twice the output resolution for smooth edges in the preview.
    image = Image.new("RGB", (1600, 960), "#f5cf9b")
    draw = ImageDraw.Draw(image)
    draw.ellipse((1010, 104, 1330, 424), fill="#fff3cc")
    draw.polygon([(0, 420), (490, 126), (1080, 510), (1600, 300), (1600, 960), (0, 960)],
                 fill="#d7704c")
    draw.polygon([(0, 624), (350, 438), (700, 632), (1340, 348), (1600, 420),
                  (1600, 960), (0, 960)], fill="#974452")
    draw.rectangle((0, 636, 1600, 960), fill="#599f9b")
    for y, width in [(651, 170), (680, 93), (704, 218), (748, 114), (790, 267)]:
        draw.rounded_rectangle((1170 - width, y, 1170 + width, y + 6), 3, fill="#f5cf9b")
    draw.polygon([(0, 364), (400, 592), (622, 683), (0, 732)], fill="#1e5056")
    draw.polygon([(1600, 496), (1246, 636), (1600, 665)], fill="#1e5056")
    draw.polygon([(0, 794), (290, 744), (650, 838), (813, 960), (0, 960)], fill="#102e40")
    for x, y, height in [(58, 845, 385), (200, 860, 507), (383, 839, 262), (512, 886, 220)]:
        for level in range(3):
            top = y - height + level * height // 5
            half = height * (level + 3) // 20
            draw.polygon([(x, top), (x - half, top + height // 2), (x + half, top + height // 2)],
                         fill="#102e40")
        draw.rectangle((x - 8, y - height // 4, x + 8, y), fill="#102e40")
    with io.BytesIO() as buffer:
        image.resize((800, 480), Image.Resampling.LANCZOS).save(buffer, format="PNG")
        return buffer.getvalue()
