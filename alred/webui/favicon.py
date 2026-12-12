"""Bundled vector marks and bounded, metadata-free browser-normalized PNG uploads."""
import base64
import binascii
import struct
import zlib
from importlib.resources import files

from .config import WebUIError

PRESETS = tuple(f'{shape}-{color}' for color in ('blue', 'red') for shape in ('cube', 'network', 'a'))
MAX_BYTES = 512 * 1024
SIGNATURE = b'\x89PNG\r\n\x1a\n'


def preset(icon):
    if icon not in PRESETS:
        raise WebUIError('WEBUI_INPUT_INVALID', 'favicon のプリセットを確認してください。', 422)
    return files('alred.webui').joinpath('data', f'favicon-{icon}.svg').read_bytes()


def _chunk(kind, data):
    return struct.pack('!I', len(data)) + kind + data + struct.pack('!I', zlib.crc32(kind + data))


def normalized_png(encoded):
    """Validate the deliberately small PNG subset emitted by canvas, without a codec.

    Bounds apply before inflate; only IHDR/IDAT/IEND survive. No file paths, SVG,
    animation, interlacing, palettes, or unknown critical chunks are accepted.
    """
    try:
        raw = base64.b64decode(encoded, validate=True)
        if len(raw) > MAX_BYTES or not raw.startswith(SIGNATURE):
            raise ValueError
        pos, header, parts, ended, data_finished = 8, None, [], False, False
        while pos < len(raw):
            if len(raw) - pos < 12:
                raise ValueError
            length = struct.unpack('!I', raw[pos:pos + 4])[0]
            kind = raw[pos + 4:pos + 8]
            end = pos + length + 12
            if end > len(raw):
                raise ValueError
            data = raw[pos + 8:end - 4]
            if zlib.crc32(kind + data) != struct.unpack('!I', raw[end - 4:end])[0]:
                raise ValueError
            if header is None and kind != b'IHDR':
                raise ValueError
            if kind == b'IHDR':
                if header is not None or length != 13:
                    raise ValueError
                width, height, depth, color, compression, filtering, interlace = struct.unpack('!IIBBBBB', data)
                if not (1 <= width <= 256 and 1 <= height <= 256) or (depth, compression, filtering, interlace) != (8, 0, 0, 0) or color not in (2, 6):
                    raise ValueError
                expected = (width * (3 if color == 2 else 4) + 1) * height
                header = data
            elif kind == b'IDAT':
                if data_finished:
                    raise ValueError
                parts.append(data)
            elif kind == b'IEND':
                if length or not parts or end != len(raw):
                    raise ValueError
                ended = True
            else:
                # Drop only known passive metadata. In particular APNG is rejected.
                if kind not in (b'sRGB', b'gAMA', b'cHRM', b'pHYs', b'tEXt', b'iTXt', b'zTXt', b'iCCP', b'eXIf'):
                    raise ValueError
                if parts:
                    data_finished = True
            pos = end
        if not ended:
            raise ValueError
        compressed = b''.join(parts)
        decoder = zlib.decompressobj()
        pixels = decoder.decompress(compressed, expected + 1)
        if len(pixels) != expected or not decoder.eof or decoder.unused_data or decoder.unconsumed_tail:
            raise ValueError
        stride = expected // height
        if any(pixels[offset] > 4 for offset in range(0, expected, stride)):
            raise ValueError
        return SIGNATURE + _chunk(b'IHDR', header) + _chunk(b'IDAT', compressed) + _chunk(b'IEND', b'')
    except (ValueError, binascii.Error, struct.error, zlib.error, UnicodeError):
        raise WebUIError('WEBUI_INPUT_INVALID', 'favicon の画像形式が不正です。PNG／JPEG を画面で選び直してください。', 422) from None
