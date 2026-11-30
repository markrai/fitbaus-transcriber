import struct
import zlib

MAX_PNG = 1024 * 1024
MAX_WIDTH = 1024
MAX_HEIGHT = 600


class DeliveryError(ValueError):
    pass


def png_dimensions(raw):
    if not 0 < len(raw) <= MAX_PNG or raw[:8] != b"\x89PNG\r\n\x1a\n":
        raise DeliveryError("Invalid normalized PNG")
    offset, width, height = 8, 0, 0
    compressed = bytearray()
    while offset + 12 <= len(raw):
        length = struct.unpack_from(">I", raw, offset)[0]
        end = offset + 12 + length
        if end > len(raw):
            break
        kind = raw[offset + 4:offset + 8]
        data = raw[offset + 8:end - 4]
        if zlib.crc32(kind + data) != struct.unpack_from(">I", raw, end - 4)[0]:
            break
        if kind == b"IHDR" and offset == 8 and length == 13:
            width, height, depth, color, comp, filt, interlace = struct.unpack(">IIBBBBB", data)
            if (not 0 < width <= MAX_WIDTH or not 0 < height <= MAX_HEIGHT
                    or (depth, color, comp, filt, interlace) != (8, 6, 0, 0, 0)):
                break
        elif kind == b"IDAT" and width:
            compressed.extend(data)
        elif kind == b"IEND" and width and length == 0 and end == len(raw) and compressed:
            expected = height * (1 + 4 * width)
            try:
                decoder = zlib.decompressobj()
                pixels = decoder.decompress(compressed, expected + 1)
                if (len(pixels) == expected and decoder.eof and not decoder.unused_data
                        and not decoder.unconsumed_tail
                        and all(pixels[i] <= 4 for i in range(0, expected, 1 + 4 * width))):
                    return width, height
            except zlib.error:
                pass
            break
        else:
            break
        offset = end
    raise DeliveryError("Invalid normalized PNG structure")
