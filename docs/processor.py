import json
import struct
import sys
import time
import zlib
from array import array
from collections import defaultdict
from pathlib import Path

import png


MAX_DIMENSION = 4096
MAX_REGIONS = 4096
RECTANGLE_FIELDS = ("x", "y", "width", "height")


class InvalidInput(ValueError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def image_header(source):
    header = source.read(33)
    if len(header) < 33 or header[:16] != b"\x89PNG\r\n\x1a\n\x00\x00\x00\x0dIHDR":
        raise InvalidInput("invalid_image", "Ожидается изображение PNG.")
    width, height, depth, color_type = struct.unpack(">IIBB", header[16:26])
    if color_type != 2 or depth not in (8, 16):
        raise InvalidInput("invalid_image", "Требуется PNG RGB без альфа-канала.")
    if not (1 <= width <= MAX_DIMENSION and 1 <= height <= MAX_DIMENSION):
        raise InvalidInput("invalid_image", "Ширина и высота должны быть от 1 до 4096 пикселей.")
    source.seek(0)
    return width, height, depth


def unique_fields(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate key: {key}")
        result[key] = value
    return result


def read_regions(path, image_width, image_height):
    try:
        rectangles = json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=unique_fields)
    except (ValueError, RecursionError) as exc:
        raise InvalidInput("invalid_regions", "regions.json должен содержать корректный JSON.") from exc
    if not isinstance(rectangles, list) or len(rectangles) > MAX_REGIONS:
        raise InvalidInput("invalid_regions", "Ожидается массив из 0–4096 прямоугольников.")
    validated = []
    for index, rectangle in enumerate(rectangles, start=1):
        if (not isinstance(rectangle, dict) or set(rectangle) != set(RECTANGLE_FIELDS)
                or any(type(rectangle[key]) is not int for key in RECTANGLE_FIELDS)):
            raise InvalidInput("invalid_region", f"Область № {index}: x, y, width, height должны быть целыми числами.")
        x, y, width, height = (rectangle[key] for key in RECTANGLE_FIELDS)
        if width <= 0 or height <= 0:
            raise InvalidInput("invalid_region", f"Область № {index}: ширина и высота должны быть положительными.")
        if x < 0 or y < 0 or x + width > image_width or y + height > image_height:
            raise InvalidInput("region_out_of_bounds", f"Область № {index} выходит за границы изображения.")
        validated.append((x, y, x + width, y + height))
    return validated


def rectangle_events(rectangles):
    events = defaultdict(list)
    for x0, y0, x1, y1 in rectangles:
        events[y0].extend(((x0, 1), (x1, -1)))
        events[y1].extend(((x0, -1), (x1, 1)))
    return events


def covered_spans(edges):
    coverage = 0
    spans = []
    for x, change in sorted(edges.items()):
        previous = coverage
        coverage += change
        if previous == 0 and coverage > 0:
            start = x
        elif previous > 0 and coverage == 0:
            spans.append((start, x))
    return spans


def write_redacted(source_rows, target, width, height, depth, rectangles):
    events = rectangle_events(rectangles)
    channels = "B" if depth == 8 else "H"
    black_row = array(channels, [0]) * (3 * width)
    edges = {}
    spans = []
    covered_pixels = 0

    def rows():
        nonlocal spans, covered_pixels
        row_count = 0
        for y, row in enumerate(source_rows):
            if y >= height or len(row) != 3 * width:
                raise InvalidInput("invalid_image", "Размер пиксельных данных не совпадает с заголовком.")
            if y in events:
                for x, change in events[y]:
                    balance = edges.get(x, 0) + change
                    if balance:
                        edges[x] = balance
                    else:
                        edges.pop(x, None)
                spans = covered_spans(edges)
            if spans:
                row = array(channels, row)
                for left, right in spans:
                    row[3 * left:3 * right] = black_row[:3 * (right - left)]
                    covered_pixels += right - left
            row_count += 1
            yield row
        if row_count != height:
            raise InvalidInput("invalid_image", "Число строк не совпадает с заголовком.")

    png.Writer(width, height, greyscale=False, bitdepth=depth).write(target, rows())
    return covered_pixels


def process(directory):
    with (directory / "input.png").open("rb") as source:
        width, height, depth = image_header(source)
        rectangles = read_regions(directory / "regions.json", width, height)
        try:
            _, _, image_rows, metadata = png.Reader(file=source).read()
            if "transparent" in metadata:
                raise InvalidInput("invalid_image", "Требуется непрозрачный PNG RGB.")
            staging = directory / "output.tmp"
            staging.mkdir()
            with (staging / "redacted.png").open("wb") as target:
                covered = write_redacted(image_rows, target, width, height, depth, rectangles)
        except (png.Error, EOFError, IndexError, struct.error, zlib.error, OverflowError) as exc:
            raise InvalidInput("invalid_image", "Структура входного PNG повреждена.") from exc
    report = {
        "regionCount": len(rectangles),
        "coveredPixels": covered,
        "unchangedPixels": width * height - covered,
        "width": width,
        "height": height,
    }
    (staging / "report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    staging.rename(directory / "output")
    return report


if __name__ == "__main__":
    if sys.platform.startswith("linux"):
        import resource

        memory_limit = 384 * 1024 * 1024
        resource.setrlimit(resource.RLIMIT_AS, (memory_limit, memory_limit))
    try:
        time.sleep(float(sys.argv[2]))
        result = process(Path(sys.argv[1]))
    except InvalidInput as exc:
        print(json.dumps({"code": exc.code, "message": str(exc)}))
        sys.exit(2)
    except MemoryError:
        print(json.dumps({"code": "image_too_large", "message": "Превышен лимит памяти декодирования PNG."}))
        sys.exit(2)
    print(json.dumps(result))
