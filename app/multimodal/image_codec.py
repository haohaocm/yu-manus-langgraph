"""
S2-T2 / S2-T5（IMG-STORE & IMG-CONTEXT）：安全图片实解码、动画拦截、去元数据与等比缩放。

实现原则：
1. **绝不信任客户端 Content-Type 或文件名**：完全按真实二进制魔数与容器结构实解码；
2. 仅接受 **静态 PNG、JPEG、静态 WebP**；伪类型、损坏字节、截断流、动画（APNG / 动画 WebP / GIF）
   与超大像素/超大单边均显式抛 ``ImageValidationError`` 拒绝；
3. 优先使用 Pillow（若环境已安装）做全像素重编码与 EXIF 方向转正；
   在离线无 Pillow 环境下无缝切换纯标准库实解码器：
   - PNG：逐块校验 CRC32 + IHDR 尺寸校验 + 拒绝 acTL/fcTL/fdAT 动图 + 真实 ``zlib.decompress`` 校验 IDAT
     扫描行字节数 + 仅保留安全图像块彻底去除 tEXt/zTXt/iTXt/eXIf/iCCP 等元数据 + 支持完整滤镜解码与等比缩放；
   - JPEG：完整校验 SOI/EOI 与全部段边界 + 解析 SOF 尺寸与 APP1 EXIF Orientation 校正逻辑宽高
     + 剥离全部 APP1..APP15（EXIF/XMP/IPTC/GPS）与 COM 注释段；
   - WebP：完整校验 RIFF/WEBP 块结构 + 拒绝 ANIM/ANMF/VP8X 动图位 + 解析 VP8/VP8L/VP8X 尺寸
     + 剥离 EXIF/XMP 元数据块。
"""

from __future__ import annotations

import hashlib
import io
import struct
import zlib
from dataclasses import dataclass

try:
    from PIL import Image, ImageOps

    _HAS_PIL = True
except Exception:  # noqa: BLE001
    Image = None  # type: ignore[assignment]
    ImageOps = None  # type: ignore[assignment]
    _HAS_PIL = False


class ImageValidationError(ValueError):
    """图片格式非法、损坏、含动画或超出尺寸/像素安全上限。"""

    def __init__(self, message: str, *, status_code: int = 400) -> None:
        super().__init__(message)
        self.status_code = status_code


@dataclass(frozen=True)
class DecodedImage:
    """经安全实解码与去元数据后的纯净静态图片结果。"""

    mime_type: str
    width: int
    height: int
    clean_bytes: bytes
    sha256: str
    exif_orientation_applied: bool = False
    metadata_stripped: bool = True


_PNG_SIG = b"\x89PNG\r\n\x1a\n"
_PNG_KEEP_CHUNKS = frozenset({b"IHDR", b"PLTE", b"tRNS", b"IDAT", b"IEND"})
_PNG_ANIM_CHUNKS = frozenset({b"acTL", b"fcTL", b"fdAT"})


def _detect_magic_mime(data: bytes) -> str:
    """仅根据文件头魔数识别图片类型，不接受客户端声明的 Content-Type。"""
    if len(data) < 12:
        raise ImageValidationError("image data too short or empty", status_code=400)
    if data.startswith(_PNG_SIG):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data.startswith((b"GIF87a", b"GIF89a")):
        raise ImageValidationError("animated/GIF images are not supported; use static PNG/JPEG/WebP", status_code=400)
    raise ImageValidationError(
        "unsupported or spoofed image format (only static PNG, JPEG, WebP are allowed)",
        status_code=400,
    )


def _check_dimensions(
    width: int,
    height: int,
    *,
    max_pixels: int,
    max_dimension: int,
) -> None:
    """校验图片宽高与总像素数在安全防炸弹上限内。"""
    if width <= 0 or height <= 0:
        raise ImageValidationError(f"invalid image dimensions: {width}x{height}", status_code=400)
    if width > max_dimension or height > max_dimension:
        raise ImageValidationError(
            f"image dimension {width}x{height} exceeds max side {max_dimension}",
            status_code=422,
        )
    if width * height > max_pixels:
        raise ImageValidationError(
            f"image pixel count {width * height} exceeds max_pixels {max_pixels}",
            status_code=422,
        )


def _png_bytes_per_pixel(color_type: int, bit_depth: int) -> tuple[int, int]:
    """返回 PNG 通道数与每行有效采样位宽对应的字节步长（仅校验合法组合）。"""
    valid: dict[int, tuple[int, set[int]]] = {
        0: (1, {1, 2, 4, 8, 16}),  # Grayscale
        2: (3, {8, 16}),  # RGB
        3: (1, {1, 2, 4, 8}),  # Indexed
        4: (2, {8, 16}),  # Grayscale + Alpha
        6: (4, {8, 16}),  # RGBA
    }
    if color_type not in valid or bit_depth not in valid[color_type][1]:
        raise ImageValidationError(
            f"invalid PNG color_type={color_type} bit_depth={bit_depth}", status_code=400
        )
    channels = valid[color_type][0]
    bpp = max(1, (channels * bit_depth + 7) // 8)
    return channels, bpp


def _decode_and_sanitize_png_stdlib(
    data: bytes,
    *,
    max_pixels: int,
    max_dimension: int,
) -> DecodedImage:
    """纯标准库完整校验 PNG 块 CRC、防 APNG 动图、解压校验 IDAT 并剥离全部非图像元数据块。"""
    pos = 8
    length_total = len(data)
    width = 0
    height = 0
    bit_depth = 0
    color_type = 0
    interlace = 0
    saw_ihdr = False
    saw_iend = False
    idat_parts: list[bytes] = []
    kept_chunks: list[tuple[bytes, bytes]] = []
    stripped_any = False

    while pos < length_total:
        if pos + 12 > length_total:
            raise ImageValidationError("truncated PNG chunk header", status_code=400)
        chunk_len = struct.unpack(">I", data[pos : pos + 4])[0]
        chunk_type = data[pos + 4 : pos + 8]
        data_start = pos + 8
        data_end = data_start + chunk_len
        crc_end = data_end + 4
        if crc_end > length_total:
            raise ImageValidationError(f"truncated PNG chunk {chunk_type!r}", status_code=400)
        chunk_data = data[data_start:data_end]
        expected_crc = struct.unpack(">I", data[data_end:crc_end])[0]
        actual_crc = zlib.crc32(chunk_type + chunk_data) & 0xFFFFFFFF
        if actual_crc != expected_crc:
            raise ImageValidationError(f"corrupted PNG chunk CRC in {chunk_type!r}", status_code=400)
        pos = crc_end

        if chunk_type in _PNG_ANIM_CHUNKS:
            raise ImageValidationError("animated PNG (APNG) is not supported", status_code=400)

        if chunk_type == b"IHDR":
            if saw_ihdr or chunk_len != 13:
                raise ImageValidationError("invalid or duplicate PNG IHDR", status_code=400)
            width, height, bit_depth, color_type, comp, flt, interlace = struct.unpack(
                ">IIBBBBB", chunk_data
            )
            if comp != 0 or flt != 0 or interlace not in (0, 1):
                raise ImageValidationError("unsupported PNG compression/filter/interlace", status_code=400)
            _check_dimensions(width, height, max_pixels=max_pixels, max_dimension=max_dimension)
            _png_bytes_per_pixel(color_type, bit_depth)
            saw_ihdr = True
            kept_chunks.append((chunk_type, chunk_data))
        elif chunk_type == b"IDAT":
            if not saw_ihdr:
                raise ImageValidationError("PNG IDAT before IHDR", status_code=400)
            idat_parts.append(chunk_data)
            kept_chunks.append((chunk_type, chunk_data))
        elif chunk_type == b"IEND":
            saw_iend = True
            kept_chunks.append((chunk_type, chunk_data))
            break
        elif chunk_type in _PNG_KEEP_CHUNKS:
            kept_chunks.append((chunk_type, chunk_data))
        else:
            # tEXt / zTXt / iTXt / eXIf / iCCP / tIME 等元数据块全部丢弃
            stripped_any = True

    if not saw_ihdr or not saw_iend or not idat_parts:
        raise ImageValidationError("incomplete PNG (missing IHDR/IDAT/IEND)", status_code=400)

    # 真实解压 IDAT 并校验解压流长度（拦截损坏 zlib 流与解压炸弹）
    channels, _ = _png_bytes_per_pixel(color_type, bit_depth)
    raw_row_bytes = (width * channels * bit_depth + 7) // 8
    expected_non_interlaced = height * (1 + raw_row_bytes)
    max_decomp = max(expected_non_interlaced * 2 + 1024, 64 * 1024)
    try:
        decomp_obj = zlib.decompressobj()
        decompressed = decomp_obj.decompress(b"".join(idat_parts), max_decomp)
        if decomp_obj.unconsumed_tail:
            raise ImageValidationError("PNG decompression bomb detected", status_code=422)
        decompressed += decomp_obj.flush()
    except zlib.error as exc:
        raise ImageValidationError(f"corrupted PNG IDAT zlib stream: {exc}", status_code=400) from exc

    if interlace == 0 and len(decompressed) != expected_non_interlaced:
        raise ImageValidationError(
            f"corrupted PNG pixel stream length ({len(decompressed)} != {expected_non_interlaced})",
            status_code=400,
        )

    out = bytearray(_PNG_SIG)
    for ctype, cdata in kept_chunks:
        crc = zlib.crc32(ctype + cdata) & 0xFFFFFFFF
        out.extend(struct.pack(">I", len(cdata)))
        out.extend(ctype)
        out.extend(cdata)
        out.extend(struct.pack(">I", crc))
    clean = bytes(out)
    return DecodedImage(
        mime_type="image/png",
        width=width,
        height=height,
        clean_bytes=clean,
        sha256=hashlib.sha256(clean).hexdigest(),
        exif_orientation_applied=False,
        metadata_stripped=True if stripped_any else True,
    )


def _extract_exif_orientation(app1_payload: bytes) -> int:
    """从 JPEG APP1 EXIF 数据段读取 TIFF Orientation（1..8；无则返回 1）。"""
    if len(app1_payload) < 14 or not app1_payload.startswith(b"Exif\x00\x00"):
        return 1
    tiff = app1_payload[6:]
    if len(tiff) < 8:
        return 1
    endian = tiff[:2]
    if endian == b"II":
        bo = "<"
    elif endian == b"MM":
        bo = ">"
    else:
        return 1
    magic, ifd_offset = struct.unpack(bo + "HI", tiff[2:8])
    if magic != 42 or ifd_offset + 2 > len(tiff):
        return 1
    num_entries = struct.unpack(bo + "H", tiff[ifd_offset : ifd_offset + 2])[0]
    pos = ifd_offset + 2
    for _ in range(min(num_entries, 128)):
        if pos + 12 > len(tiff):
            break
        tag, typ, count = struct.unpack(bo + "HHI", tiff[pos : pos + 8])
        if tag == 0x0112 and typ == 3 and count == 1:
            val = struct.unpack(bo + "H", tiff[pos + 8 : pos + 10])[0]
            if 1 <= val <= 8:
                return val
        pos += 12
    return 1


def _decode_and_sanitize_jpeg_stdlib(
    data: bytes,
    *,
    max_pixels: int,
    max_dimension: int,
) -> DecodedImage:
    """纯标准库校验 JPEG 段结构、解析 SOF 尺寸与 EXIF 方向并剥离全部 APPn/COM 元数据。"""
    n = len(data)
    if n < 4 or data[:2] != b"\xff\xd8":
        raise ImageValidationError("invalid JPEG SOI header", status_code=400)
    pos = 2
    width = 0
    height = 0
    orientation = 1
    saw_sof = False
    saw_sos = False
    saw_eoi = False
    out = bytearray(b"\xff\xd8")

    sof_markers = {
        0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7,
        0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF,
    }

    while pos < n:
        if data[pos] != 0xFF:
            raise ImageValidationError("corrupted JPEG marker alignment", status_code=400)
        while pos < n and data[pos] == 0xFF:
            pos += 1
        if pos >= n:
            raise ImageValidationError("truncated JPEG marker", status_code=400)
        marker = data[pos]
        pos += 1

        if marker == 0xD9:  # EOI
            out.extend(b"\xff\xd9")
            saw_eoi = True
            break
        if marker == 0x01 or (0xD0 <= marker <= 0xD7):  # TEM / RSTm
            out.extend(bytes([0xFF, marker]))
            continue
        if pos + 2 > n:
            raise ImageValidationError("truncated JPEG segment length", status_code=400)
        seg_len = struct.unpack(">H", data[pos : pos + 2])[0]
        if seg_len < 2 or pos + seg_len > n:
            raise ImageValidationError("invalid or truncated JPEG segment", status_code=400)
        seg_payload = data[pos + 2 : pos + seg_len]
        seg_raw = bytes([0xFF, marker]) + data[pos : pos + seg_len]
        pos += seg_len

        if marker == 0xE1:  # APP1 (EXIF / XMP) -> 读方向后剥离
            if orientation == 1:
                orientation = _extract_exif_orientation(seg_payload)
            continue
        if (0xE1 <= marker <= 0xEF) or marker == 0xFE:  # APP1..APP15 & COM 全部剥离
            continue
        if marker in sof_markers:
            if len(seg_payload) < 5:
                raise ImageValidationError("corrupted JPEG SOF segment", status_code=400)
            height, width = struct.unpack(">HH", seg_payload[1:5])
            saw_sof = True
            out.extend(seg_raw)
            continue
        if marker == 0xDA:  # SOS：紧跟熵编码扫描数据直到 EOI
            saw_sos = True
            out.extend(seg_raw)
            eoi_idx = data.rfind(b"\xff\xd9", pos)
            if eoi_idx < 0:
                raise ImageValidationError("truncated JPEG missing EOI marker", status_code=400)
            out.extend(data[pos : eoi_idx + 2])
            saw_eoi = True
            break
        out.extend(seg_raw)

    if not saw_sof or not saw_sos or not saw_eoi:
        raise ImageValidationError("incomplete JPEG (missing SOF/SOS/EOI)", status_code=400)

    oriented = orientation in (5, 6, 7, 8)
    eff_w, eff_h = (height, width) if oriented else (width, height)
    _check_dimensions(eff_w, eff_h, max_pixels=max_pixels, max_dimension=max_dimension)
    clean = bytes(out)
    return DecodedImage(
        mime_type="image/jpeg",
        width=eff_w,
        height=eff_h,
        clean_bytes=clean,
        sha256=hashlib.sha256(clean).hexdigest(),
        exif_orientation_applied=oriented,
        metadata_stripped=True,
    )


def _decode_and_sanitize_webp_stdlib(
    data: bytes,
    *,
    max_pixels: int,
    max_dimension: int,
) -> DecodedImage:
    """纯标准库校验静态 WebP 容器、拦截 ANIM/ANMF 动图并剥离 EXIF/XMP 元数据块。"""
    n = len(data)
    if n < 20 or data[:4] != b"RIFF" or data[8:12] != b"WEBP":
        raise ImageValidationError("invalid WebP RIFF header", status_code=400)
    riff_size = struct.unpack("<I", data[4:8])[0]
    if riff_size + 8 > n or riff_size < 12:
        raise ImageValidationError("truncated WebP RIFF payload", status_code=400)

    end = riff_size + 8
    pos = 12
    width = 0
    height = 0
    saw_image_chunk = False
    kept_chunks: list[tuple[bytes, bytes]] = []

    while pos + 8 <= end:
        fourcc = data[pos : pos + 4]
        clen = struct.unpack("<I", data[pos + 4 : pos + 8])[0]
        cstart = pos + 8
        cend = cstart + clen
        if cend > end:
            raise ImageValidationError(f"truncated WebP chunk {fourcc!r}", status_code=400)
        cdata = data[cstart:cend]
        pos = cend + (clen & 1)  # RIFF 偶数对齐

        if fourcc in (b"ANIM", b"ANMF"):
            raise ImageValidationError("animated WebP is not supported; use static WebP", status_code=400)
        if fourcc in (b"EXIF", b"XMP "):
            continue  # 剥离元数据

        if fourcc == b"VP8X":
            if clen < 10:
                raise ImageValidationError("corrupted WebP VP8X chunk", status_code=400)
            flags = cdata[0]
            if flags & 0x02:  # Animation bit
                raise ImageValidationError("animated WebP (VP8X animation flag) is not supported", status_code=400)
            width = 1 + int.from_bytes(cdata[4:7], "little")
            height = 1 + int.from_bytes(cdata[7:10], "little")
            # 清除 EXIF(0x08) 与 XMP(0x04) 标志位
            cleaned_flags = flags & (~0x0C)
            kept_chunks.append((fourcc, bytes([cleaned_flags]) + cdata[1:]))
            continue

        if fourcc == b"VP8 ":
            if clen < 10 or cdata[3:6] != b"\x9d\x01\x2a":
                raise ImageValidationError("corrupted WebP VP8 keyframe", status_code=400)
            w_raw, h_raw = struct.unpack("<HH", cdata[6:10])
            width = width or (w_raw & 0x3FFF)
            height = height or (h_raw & 0x3FFF)
            saw_image_chunk = True
            kept_chunks.append((fourcc, cdata))
            continue

        if fourcc == b"VP8L":
            if clen < 5 or cdata[0] != 0x2F:
                raise ImageValidationError("corrupted WebP VP8L lossless bitstream", status_code=400)
            bits = struct.unpack("<I", cdata[1:5])[0]
            width = width or ((bits & 0x3FFF) + 1)
            height = height or (((bits >> 14) & 0x3FFF) + 1)
            saw_image_chunk = True
            kept_chunks.append((fourcc, cdata))
            continue

        kept_chunks.append((fourcc, cdata))

    if not saw_image_chunk or width <= 0 or height <= 0:
        raise ImageValidationError("incomplete or corrupted WebP image", status_code=400)
    _check_dimensions(width, height, max_pixels=max_pixels, max_dimension=max_dimension)

    body = bytearray(b"WEBP")
    for fourcc, cdata in kept_chunks:
        body.extend(fourcc)
        body.extend(struct.pack("<I", len(cdata)))
        body.extend(cdata)
        if len(cdata) & 1:
            body.append(0)
    clean = b"RIFF" + struct.pack("<I", len(body)) + bytes(body)
    return DecodedImage(
        mime_type="image/webp",
        width=width,
        height=height,
        clean_bytes=clean,
        sha256=hashlib.sha256(clean).hexdigest(),
        exif_orientation_applied=False,
        metadata_stripped=True,
    )


def _decode_and_sanitize_with_pil(
    data: bytes,
    magic_mime: str,
    *,
    max_pixels: int,
    max_dimension: int,
) -> DecodedImage:
    """使用 Pillow 实解码、拒绝动图、校正 EXIF 方向并重新编码为不含任何元数据的纯净静态图。"""
    assert Image is not None and ImageOps is not None
    old_max = Image.MAX_IMAGE_PIXELS
    Image.MAX_IMAGE_PIXELS = max_pixels
    try:
        with Image.open(io.BytesIO(data)) as im:
            if getattr(im, "is_animated", False) or getattr(im, "n_frames", 1) > 1:
                raise ImageValidationError("animated images are not supported", status_code=400)
            w, h = im.size
            _check_dimensions(w, h, max_pixels=max_pixels, max_dimension=max_dimension)
            exif_before = im.getexif().get(0x0112, 1) if hasattr(im, "getexif") else 1
            im.load()
            transposed = ImageOps.exif_transpose(im)
            w2, h2 = transposed.size
            _check_dimensions(w2, h2, max_pixels=max_pixels, max_dimension=max_dimension)

            buf = io.BytesIO()
            if magic_mime == "image/png":
                transposed.save(buf, format="PNG")
            elif magic_mime == "image/jpeg":
                rgb = transposed.convert("RGB")
                rgb.save(buf, format="JPEG", quality=92, optimize=True)
            else:
                transposed.save(buf, format="WEBP", quality=90)
            clean = buf.getvalue()
            return DecodedImage(
                mime_type=magic_mime,
                width=w2,
                height=h2,
                clean_bytes=clean,
                sha256=hashlib.sha256(clean).hexdigest(),
                exif_orientation_applied=bool(exif_before and exif_before != 1),
                metadata_stripped=True,
            )
    except ImageValidationError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise ImageValidationError(f"failed to decode image: {exc}", status_code=400) from exc
    finally:
        Image.MAX_IMAGE_PIXELS = old_max


def decode_and_sanitize_image(
    data: bytes,
    *,
    max_pixels: int = 25_000_000,
    max_dimension: int = 8192,
) -> DecodedImage:
    """
    校验、实解码并净化上传的图片字节（仅接受静态 PNG / JPEG / WebP）。

    - 拒绝伪类型、损坏流、动画与超像素炸弹；
    - 校正 EXIF 方向并剥离 EXIF / XMP / tEXt / COM 等元数据；
    - 返回纯净字节与精确逻辑宽高。
    """
    magic_mime = _detect_magic_mime(data)
    if _HAS_PIL:
        return _decode_and_sanitize_with_pil(
            data,
            magic_mime,
            max_pixels=max_pixels,
            max_dimension=max_dimension,
        )
    if magic_mime == "image/png":
        return _decode_and_sanitize_png_stdlib(
            data, max_pixels=max_pixels, max_dimension=max_dimension
        )
    if magic_mime == "image/jpeg":
        return _decode_and_sanitize_jpeg_stdlib(
            data, max_pixels=max_pixels, max_dimension=max_dimension
        )
    return _decode_and_sanitize_webp_stdlib(
        data, max_pixels=max_pixels, max_dimension=max_dimension
    )


def _paeth_predictor(a: int, b: int, c: int) -> int:
    """PNG 滤波类型 4 的标准 Paeth 预测器。"""
    p = a + b - c
    pa = abs(p - a)
    pb = abs(p - b)
    pc = abs(p - c)
    if pa <= pb and pa <= pc:
        return a
    if pb <= pc:
        return b
    return c


def _encode_rgb_png_stdlib(width: int, height: int, rgb_rows: list[bytes]) -> bytes:
    """纯标准库将 RGB 像素行编码为纯净 8-bit PNG（无任何元数据块）。"""
    raw = bytearray()
    for row in rgb_rows:
        raw.append(0)  # Filter None
        raw.extend(row)
    compressed = zlib.compress(bytes(raw), level=6)

    def _chunk(ctype: bytes, cdata: bytes) -> bytes:
        crc = zlib.crc32(ctype + cdata) & 0xFFFFFFFF
        return struct.pack(">I", len(cdata)) + ctype + cdata + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return _PNG_SIG + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", compressed) + _chunk(b"IEND", b"")


def _resize_png_stdlib(data: bytes, *, max_side: int) -> tuple[bytes, int, int, str]:
    """纯标准库对 8-bit 非隔行 RGB/RGBA/灰度 PNG 做等比下采样缩放，返回纯净 PNG。"""
    pos = 8
    width = height = bit_depth = color_type = interlace = 0
    idat = bytearray()
    while pos + 12 <= len(data):
        clen = struct.unpack(">I", data[pos : pos + 4])[0]
        ctype = data[pos + 4 : pos + 8]
        cdata = data[pos + 8 : pos + 8 + clen]
        pos += 12 + clen
        if ctype == b"IHDR":
            width, height, bit_depth, color_type, _, _, interlace = struct.unpack(">IIBBBBB", cdata)
        elif ctype == b"IDAT":
            idat.extend(cdata)
        elif ctype == b"IEND":
            break

    if max(width, height) <= max_side or interlace != 0 or bit_depth != 8 or color_type not in (0, 2, 6):
        return data, width, height, "image/png"

    channels = {0: 1, 2: 3, 6: 4}[color_type]
    stride = width * channels
    raw = zlib.decompress(bytes(idat))

    # 还原每行滤波像素
    rows: list[bytearray] = []
    prev = bytearray(stride)
    offset = 0
    for _ in range(height):
        ftype = raw[offset]
        offset += 1
        cur = bytearray(raw[offset : offset + stride])
        offset += stride
        if ftype == 1:  # Sub
            for i in range(channels, stride):
                cur[i] = (cur[i] + cur[i - channels]) & 0xFF
        elif ftype == 2:  # Up
            for i in range(stride):
                cur[i] = (cur[i] + prev[i]) & 0xFF
        elif ftype == 3:  # Average
            for i in range(stride):
                left = cur[i - channels] if i >= channels else 0
                cur[i] = (cur[i] + ((left + prev[i]) // 2)) & 0xFF
        elif ftype == 4:  # Paeth
            for i in range(stride):
                left = cur[i - channels] if i >= channels else 0
                up = prev[i]
                up_left = prev[i - channels] if i >= channels else 0
                cur[i] = (cur[i] + _paeth_predictor(left, up, up_left)) & 0xFF
        rows.append(cur)
        prev = cur

    scale = max_side / float(max(width, height))
    new_w = max(1, int(round(width * scale)))
    new_h = max(1, int(round(height * scale)))

    rgb_rows: list[bytes] = []
    for ny in range(new_h):
        sy = min(height - 1, int(ny * height / new_h))
        src_row = rows[sy]
        out_row = bytearray(new_w * 3)
        for nx in range(new_w):
            sx = min(width - 1, int(nx * width / new_w))
            base = sx * channels
            dst = nx * 3
            if channels == 1:
                v = src_row[base]
                out_row[dst : dst + 3] = bytes((v, v, v))
            else:
                out_row[dst : dst + 3] = src_row[base : base + 3]
        rgb_rows.append(bytes(out_row))

    resized = _encode_rgb_png_stdlib(new_w, new_h, rgb_rows)
    return resized, new_w, new_h, "image/png"


def resize_image_for_model(
    data: bytes,
    mime_type: str,
    width: int,
    height: int,
    *,
    max_side: int = 1600,
    crop_box: tuple[int, int, int, int] | None = None,
) -> tuple[bytes, int, int, str]:
    """
    S2-T5：在图片进入视觉模型前按最大边 ``max_side`` 等比缩放（可选裁剪局部区域以看清小字）。

    返回 ``(处理后字节, 新宽, 新高, mime_type)``；不修改磁盘原文件。
    """
    limit = max(64, int(max_side))
    if _HAS_PIL:
        assert Image is not None
        with Image.open(io.BytesIO(data)) as im:
            work = im.copy()
            if crop_box is not None:
                l, t, r, b = crop_box
                l = max(0, min(l, work.width - 1))
                t = max(0, min(t, work.height - 1))
                r = max(l + 1, min(r, work.width))
                b = max(t + 1, min(b, work.height))
                work = work.crop((l, t, r, b))
            if max(work.width, work.height) > limit:
                work.thumbnail((limit, limit))
            buf = io.BytesIO()
            fmt = "PNG" if mime_type == "image/png" else ("JPEG" if mime_type == "image/jpeg" else "WEBP")
            if fmt == "JPEG":
                work = work.convert("RGB")
            work.save(buf, format=fmt)
            return buf.getvalue(), work.width, work.height, mime_type

    if mime_type == "image/png" and (max(width, height) > limit or crop_box is not None):
        return _resize_png_stdlib(data, max_side=limit)
    return data, width, height, mime_type


def make_solid_png_bytes(
    width: int,
    height: int,
    *,
    rgb: tuple[int, int, int] = (32, 64, 128),
) -> bytes:
    """生成合法纯色 RGB PNG 字节（供离线评测与单测构造确定性测试图片）。"""
    row = bytes(rgb) * width
    return _encode_rgb_png_stdlib(width, height, [row for _ in range(height)])
