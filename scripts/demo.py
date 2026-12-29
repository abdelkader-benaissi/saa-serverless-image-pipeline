"""Render the same sample used in the AWS smoke test, entirely offline."""

import argparse
from pathlib import Path

from imaging import inspect_image, resize_image, stamp
from sample import make_sample


def render(directory):
    directory.mkdir(parents=True, exist_ok=True)
    data = make_sample()
    source = inspect_image(data)
    (directory / "source.png").write_bytes(data)
    print(f"source.png: {source['width']} x {source['height']}")
    for variant, image in resize_image(data).items():
        path = directory / f"{variant}.jpg"
        stamp(image).save(path, format="JPEG", quality=88)
        print(f"{path.name}: {image.width} x {image.height}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=Path("demo-output"))
    render(parser.parse_args().out)
