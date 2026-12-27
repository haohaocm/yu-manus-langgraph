"""
S2-T2 / S2-T6（IMG-STORE & IMG-LIFE）：安全图片上传、实解码、去元数据、隔离与生命周期测试。

覆盖：
1. 合法 PNG / JPEG（含 EXIF Orientation=6 + COM）/ 静态 WebP（含 EXIF）上传返回 201，
   存非公开目录、去元数据、校正方向；
2. 伪类型、损坏流、超单图上限、APNG/GIF/动画 WebP、超大像素全部拒绝且磁盘零残留；
3. 跨归属/跨会话读取返回 403，同名图片不同会话不串图，删除后旧 ID 不可复用（410）；
4. 活动运行 pin 保护不被并发清理打断，释放后过期与孤儿草稿清理生效；
5. 功能开关关闭上传返回 503，配置了 INGRESS_API_KEY 时 /attachments 受保护。
"""

from __future__ import annotations

import struct
import zlib
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import app.main as main_mod
from app.config import get_settings
from app.multimodal.contracts import (
    AttachmentAccessError,
    get_attachment_registry,
    reset_attachment_registry_for_tests,
)
from app.multimodal.image_codec import make_solid_png_bytes
from app.multimodal.store import get_attachment_store, reset_attachment_store_for_tests


def _make_png_with_text_metadata(width: int, height: int, *, secret_text: bytes = b"GPS=39.9,116.4") -> bytes:
    """构造含 tEXt 元数据块的合法 PNG，用于验证元数据被彻底剥离。"""
    base = make_solid_png_bytes(width, height)
    # 插在 IEND（最后 12 字节）之前
    tdata = b"Comment\x00" + secret_text
    tcrc = zlib.crc32(b"tEXt" + tdata) & 0xFFFFFFFF
    tchunk = struct.pack(">I", len(tdata)) + b"tEXt" + tdata + struct.pack(">I", tcrc)
    return base[:-12] + tchunk + base[-12:]


def _make_apng_bytes(width: int = 8, height: int = 8) -> bytes:
    """构造含 acTL 块的动画 PNG（APNG），用于验证动图拦截。"""
    base = make_solid_png_bytes(width, height)
    actl_data = struct.pack(">II", 2, 0)  # 2 frames
    crc = zlib.crc32(b"acTL" + actl_data) & 0xFFFFFFFF
    actl = struct.pack(">I", len(actl_data)) + b"acTL" + actl_data + struct.pack(">I", crc)
    # 插在 IHDR 之后（8 + 25 = 33）
    return base[:33] + actl + base[33:]


def _make_jpeg_with_exif_and_comment(
    width: int = 40,
    height: int = 20,
    *,
    orientation: int = 6,
    comment: bytes = b"SECRET_CAMERA_GPS",
) -> bytes:
    """构造含 APP1 EXIF Orientation 与 COM 注释段的合法结构 JPEG。"""
    # TIFF little-endian header + 1 IFD entry (tag 0x0112 Orientation)
    tiff = (
        b"II"
        + struct.pack("<HI", 42, 8)
        + struct.pack("<H", 1)
        + struct.pack("<HHII", 0x0112, 3, 1, orientation)
        + struct.pack("<I", 0)
    )
    app1_payload = b"Exif\x00\x00" + tiff
    app1 = b"\xff\xe1" + struct.pack(">H", len(app1_payload) + 2) + app1_payload
    com = b"\xff\xfe" + struct.pack(">H", len(comment) + 2) + comment
    # SOF0: precision=8, height, width, 1 component
    sof_payload = struct.pack(">BHHBBBB", 8, height, width, 1, 1, 0x11, 0)
    sof0 = b"\xff\xc0" + struct.pack(">H", len(sof_payload) + 2) + sof_payload
    # Minimal SOS + entropy payload + EOI
    sos_payload = bytes([1, 1, 0, 0, 63, 0])
    sos = b"\xff\xda" + struct.pack(">H", len(sos_payload) + 2) + sos_payload
    return b"\xff\xd8" + app1 + com + sof0 + sos + b"\x00\x11\x22\xff\xd9"


def _make_static_webp_with_exif(width: int = 32, height: int = 24, *, animated: bool = False) -> bytes:
    """构造含 EXIF 元数据块的静态（或动画）WebP 容器字节。"""
    # VP8X chunk: flags(1) + reserved(3) + width-1(3 LE) + height-1(3 LE)
    flags = 0x08 | (0x02 if animated else 0x00)
    vp8x_data = bytes([flags, 0, 0, 0]) + (width - 1).to_bytes(3, "little") + (height - 1).to_bytes(3, "little")
    # Minimal valid VP8L lossless header: signature 0x2f + 14-bit (w-1) + 14-bit (h-1)
    bits = ((width - 1) & 0x3FFF) | (((height - 1) & 0x3FFF) << 14)
    vp8l_data = b"\x2f" + struct.pack("<I", bits) + b"\x00\x00\x00"
    exif_data = b"EXIF_GPS_SECRET_PAYLOAD"

    def _chunk(fourcc: bytes, payload: bytes) -> bytes:
        pad = b"\x00" if (len(payload) & 1) else b""
        return fourcc + struct.pack("<I", len(payload)) + payload + pad

    body = b"WEBP" + _chunk(b"VP8X", vp8x_data) + _chunk(b"VP8L", vp8l_data) + _chunk(b"EXIF", exif_data)
    if animated:
        body += _chunk(b"ANIM", b"\x00" * 6)
    return b"RIFF" + struct.pack("<I", len(body)) + body


@pytest.fixture(autouse=True)
def _isolated_store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """隔离每个用例的私有附件目录与注册表。"""
    priv_dir = tmp_path / "private_attachments"
    monkeypatch.setenv("MULTIMODAL_STORAGE_DIR", str(priv_dir))
    get_settings.cache_clear()
    reset_attachment_registry_for_tests()
    reset_attachment_store_for_tests(storage_dir=priv_dir)
    yield priv_dir
    reset_attachment_registry_for_tests()
    get_settings.cache_clear()


def test_valid_png_jpeg_static_webp_return_201_strip_metadata_and_apply_exif_orientation(
    _isolated_store: Path,
) -> None:
    """合法 PNG / JPEG（含 EXIF 旋转） / 静态 WebP 上传返回 201，去元数据且非公开落盘。"""
    client = TestClient(main_mod.app)

    # 1. PNG（带 tEXt 元数据）
    png_raw = _make_png_with_text_metadata(24, 16, secret_text=b"SECRET_PNG_GPS")
    r_png = client.post(
        "/attachments",
        files={"file": ("shot.png", png_raw, "image/png")},
        headers={"X-Session-Owner": "owner_1"},
    )
    assert r_png.status_code == 201
    png_meta = r_png.json()["attachment"]
    assert png_meta["mime_type"] == "image/png"
    assert png_meta["width"] == 24 and png_meta["height"] == 16
    _, saved_png = get_attachment_store().read_bytes(png_meta["id"], owner_id="owner_1")
    assert b"SECRET_PNG_GPS" not in saved_png

    # 2. JPEG（原 40x20 + Orientation=6 -> 逻辑宽高转正为 20x40，且去 EXIF/COM）
    jpg_raw = _make_jpeg_with_exif_and_comment(40, 20, orientation=6, comment=b"SECRET_CAM_COM")
    r_jpg = client.post(
        "/attachments",
        files={"file": ("photo.jpg", jpg_raw, "image/jpeg")},
        headers={"X-Session-Owner": "owner_1"},
    )
    assert r_jpg.status_code == 201
    jpg_meta = r_jpg.json()["attachment"]
    assert jpg_meta["mime_type"] == "image/jpeg"
    assert jpg_meta["width"] == 20 and jpg_meta["height"] == 40
    _, saved_jpg = get_attachment_store().read_bytes(jpg_meta["id"], owner_id="owner_1")
    assert b"SECRET_CAM_COM" not in saved_jpg
    assert b"Exif\x00\x00" not in saved_jpg

    # 3. 静态 WebP（去 EXIF 块）
    webp_raw = _make_static_webp_with_exif(32, 24, animated=False)
    r_webp = client.post(
        "/attachments",
        files={"file": ("ui.webp", webp_raw, "image/webp")},
        headers={"X-Session-Owner": "owner_1"},
    )
    assert r_webp.status_code == 201
    webp_meta = r_webp.json()["attachment"]
    assert webp_meta["mime_type"] == "image/webp"
    assert webp_meta["width"] == 32 and webp_meta["height"] == 24
    _, saved_webp = get_attachment_store().read_bytes(webp_meta["id"], owner_id="owner_1")
    assert b"EXIF_GPS_SECRET_PAYLOAD" not in saved_webp

    # 确认文件落在非公开目录（不落在 app/static）
    assert len(list(_isolated_store.iterdir())) == 3
    assert "app/static" not in _isolated_store.as_posix().lower()


def test_spoofed_corrupt_oversized_animated_and_huge_pixel_uploads_rejected_with_zero_residue(
    _isolated_store: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """伪类型、损坏流、超字节上限、动画、超大像素均拒绝，且存储目录保持 0 文件残留。"""
    monkeypatch.setenv("MULTIMODAL_MAX_IMAGE_BYTES", "2048")
    monkeypatch.setenv("MULTIMODAL_MAX_PIXELS", "1000")
    get_settings.cache_clear()
    client = TestClient(main_mod.app)

    bad_payloads = [
        ("spoof.png", b"<html><script>alert(1)</script></html>", "image/png", 400),
        ("gif.png", b"GIF89a\x01\x00\x01\x00\x00\x00\x00;", "image/png", 400),
        ("corrupt.png", make_solid_png_bytes(8, 8)[:-5] + b"XXXXX", "image/png", 400),
        ("apng.png", _make_apng_bytes(8, 8), "image/png", 400),
        ("anim.webp", _make_static_webp_with_exif(16, 16, animated=True), "image/webp", 400),
        ("oversize.png", b"\x89PNG\r\n\x1a\n" + (b"0" * 3000), "image/png", 413),
        # 40 * 30 = 1200 > max_pixels(1000)
        ("huge_pixels.png", make_solid_png_bytes(40, 30), "image/png", 422),
    ]
    for fname, data, mime, expected_status in bad_payloads:
        resp = client.post(
            "/attachments",
            files={"file": (fname, data, mime)},
            headers={"X-Session-Owner": "owner_bad"},
        )
        assert resp.status_code == expected_status, (
            f"case {fname!r}: expected {expected_status}, got {resp.status_code} ({resp.text})"
        )

    # 断言非公开存储目录零残留（无临时文件、无脏图片，甚至未创建目录）
    assert (not _isolated_store.exists()) or list(_isolated_store.iterdir()) == []


def test_cross_session_isolation_same_filename_delete_no_reuse_and_pin_safe_cleanup(
    _isolated_store: Path,
) -> None:
    """跨会话拒绝 403、同名图不串图、删后旧 ID 永久失效（410）、pin 保护并发清理。"""
    client = TestClient(main_mod.app)
    img_a = make_solid_png_bytes(10, 10, rgb=(255, 0, 0))
    img_b = make_solid_png_bytes(10, 10, rgb=(0, 255, 0))

    r_a = client.post(
        "/attachments",
        files={"file": ("screenshot.png", img_a, "image/png")},
        headers={"X-Session-Owner": "sess_A"},
    )
    r_b = client.post(
        "/attachments",
        files={"file": ("screenshot.png", img_b, "image/png")},
        headers={"X-Session-Owner": "sess_B"},
    )
    assert r_a.status_code == 201 and r_b.status_code == 201
    id_a = r_a.json()["id"]
    id_b = r_b.json()["id"]
    assert id_a != id_b

    # 跨会话读元数据与内容均 403
    assert client.get(f"/attachments/{id_a}", headers={"X-Session-Owner": "sess_B"}).status_code == 403
    assert client.get(f"/attachments/{id_a}/content", headers={"X-Session-Owner": "sess_B"}).status_code == 403

    # 同名文件互不串图
    ca = client.get(f"/attachments/{id_a}/content", headers={"X-Session-Owner": "sess_A"})
    cb = client.get(f"/attachments/{id_b}/content", headers={"X-Session-Owner": "sess_B"})
    assert ca.status_code == 200 and cb.status_code == 200
    assert ca.content != cb.content

    # 活动运行 pin 住 id_a 时，孤儿清理作业不会删除它
    reg = get_attachment_registry()
    reg.pin([id_a])
    try:
        r_clean = client.post("/attachments/cleanup?orphan_older_than_sec=0")
        assert r_clean.status_code == 200
        assert id_a not in r_clean.json()["removed_ids"]
        assert id_b in r_clean.json()["removed_ids"]
        # id_a 在并发清理后仍可安全读取
        assert client.get(f"/attachments/{id_a}/content", headers={"X-Session-Owner": "sess_A"}).status_code == 200
    finally:
        reg.unpin([id_a])

    # 删除 id_a 后旧 ID 不可复用，物理文件清盘
    r_del = client.delete(f"/attachments/{id_a}", headers={"X-Session-Owner": "sess_A"})
    assert r_del.status_code == 200
    assert client.get(f"/attachments/{id_a}", headers={"X-Session-Owner": "sess_A"}).status_code == 410
    assert client.get(f"/attachments/{id_a}/content", headers={"X-Session-Owner": "sess_A"}).status_code == 410
    with pytest.raises(AttachmentAccessError):
        reg.bind_for_run([id_a], thread_id="th-1", run_id="r-1", owner_id="sess_A")
    assert list(_isolated_store.iterdir()) == []


def test_upload_feature_flag_and_ingress_key_protection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """上传回滚开关关闭返回 503；开启 INGRESS_API_KEY 时 /attachments 要求密钥。"""
    client = TestClient(main_mod.app)

    monkeypatch.setenv("MULTIMODAL_UPLOAD_ENABLED", "false")
    get_settings.cache_clear()
    r_off = client.post(
        "/attachments",
        files={"file": ("a.png", make_solid_png_bytes(8, 8), "image/png")},
    )
    assert r_off.status_code == 503

    monkeypatch.setenv("MULTIMODAL_UPLOAD_ENABLED", "true")
    monkeypatch.setenv("INGRESS_API_KEY", "top-secret-key")
    get_settings.cache_clear()
    assert client.get("/attachments/config").status_code == 401
    assert (
        client.get("/attachments/config", headers={"X-Manus-Key": "top-secret-key"}).status_code
        == 200
    )
