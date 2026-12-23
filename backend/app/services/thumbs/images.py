"""通过文件流生成三档 JPEG 缓存，不把原图复制到本地。"""
from __future__ import annotations

import hashlib
import io
import os
import struct
import tempfile
from pathlib import Path
from typing import BinaryIO

from PIL import Image, ImageOps, UnidentifiedImageError

VARIANT_SIZES = (300, 1600, 1024)
PREVIEW_MAX_BYTES = 48 * 1024 * 1024
IMAGE_SUFFIXES = (".jpg", ".jpeg", ".png")
MATERIAL_FORMATS = {".bmp": "BMP", ".gif": "GIF", ".webp": "WEBP", ".tif": "TIFF", ".tiff": "TIFF"}


def is_preview_image(name: str) -> bool:
    return name.lower().endswith((*IMAGE_SUFFIXES, *MATERIAL_FORMATS))


class ImageDecodeError(Exception):
    """可安全向用户展示的图像解码失败原因。"""


class DigestReader(io.RawIOBase):
    """在解码器的有界缓冲层下累计 SHA-256，不保留原图副本。"""

    def __init__(self, source: BinaryIO) -> None:
        self.source = source
        self._digest = hashlib.sha256()
        self._position = 0
        self._rewind = False

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self._position

    def seek(self, offset: int, whence: int = 0) -> int:
        position = self.source.seek(offset, whence)
        # 常见的探测格式、重新读取 JPEG 头都在 BufferedReader 内完成。
        # 解码器若跨缓冲区跳读，按原逻辑在同一只读句柄上重新完整校验。
        if position != self._position:
            self._rewind = True
        self._position = position
        return position

    def readinto(self, buffer) -> int:
        data = self.source.read(len(buffer))
        if not self._rewind:
            self._digest.update(data)
        size = len(data)
        self._position += size
        buffer[:size] = data
        return size

    def finish(self) -> str:
        if self._rewind:
            self.source.seek(0)
            self._digest = hashlib.sha256()
        # PIL 可能在首帧或 JPEG 结束标记处停止，剩余字节同样计入指纹。
        while block := self.source.read(1024 * 1024):
            self._digest.update(block)
        return self._digest.hexdigest()


def _decode(source: BinaryIO, pixel_limit: int | None = Image.MAX_IMAGE_PIXELS,
            formats: tuple[str, ...] = ("JPEG", "PNG")) -> Image.Image:
    try:
        # 主图和二创只允许 JPEG、PNG。资料预览按扩展名单独启用解码器，只读取首帧。
        with Image.open(source, formats=formats) as original:
            original.seek(0)
            if pixel_limit is not None and original.width * original.height > pixel_limit:
                raise ImageDecodeError("图片像素过大，无法生成缩略图")
            original.load()
            ImageOps.exif_transpose(original, in_place=True)
            if "A" in original.getbands() or "transparency" in original.info:
                rgba = original if original.mode == "RGBA" else original.convert("RGBA")
                decoded = Image.new("RGB", rgba.size, "white")
                decoded.paste(rgba, mask=rgba)
            else:
                # Image.open 的上下文释放输入句柄，已 load 的像素可以继续使用。
                decoded = original if original.mode == "RGB" else original.convert("RGB")
            decoded.info.clear()
            return decoded
    except Image.DecompressionBombError:
        raise ImageDecodeError("图片像素过大，无法生成缩略图") from None
    except (UnidentifiedImageError, OSError, ValueError, SyntaxError, EOFError, struct.error, OverflowError, MemoryError):
        raise ImageDecodeError("图片损坏或无法解码") from None


def render_preview(source: BinaryIO, size: int, *, material_name: str = "") -> bytes:
    decoder = MATERIAL_FORMATS.get(Path(material_name).suffix.lower())
    formats = (decoder,) if decoder else ("JPEG", "PNG")
    with _decode(source, 24_000_000, formats) as image, io.BytesIO() as output:
        image.thumbnail((size, size), Image.Resampling.LANCZOS)
        image.save(output, format="JPEG", quality=85)
        return output.getvalue()


def cached_variant(directory: Path, size: int) -> bytes | None:
    """校验本地 JPEG 的规格和解码结果，损坏缓存视作缺失。"""
    try:
        with (directory / f"{size}.jpg").open("rb") as stream:
            limit = size * size * 4 + 65536
            picture = stream.read(limit + 1)
        if len(picture) > limit or not picture.endswith(b"\xff\xd9"):
            return None
        with Image.open(io.BytesIO(picture), formats=("JPEG",)) as image:
            if image.mode != "RGB" or not 0 < min(image.size) <= max(image.size) <= size:
                return None
            image.load()
        return picture
    except (OSError, ValueError, SyntaxError, EOFError, Image.DecompressionBombError):
        return None


def render_variants(source: BinaryIO, destination: Path, sizes: tuple[int, ...] = VARIANT_SIZES) -> None:
    """校正方向后保比例缩小；小图不放大，临时文件全部完成才发布。"""
    temporary: list[tuple[Path, Path]] = []
    with _decode(source) as decoded:
        destination.mkdir(parents=True, exist_ok=True)
        try:
            for size in sizes:
                # 各档都从同一份已校正原图缩放，避免全尺寸 copy 和级联缩放。
                factor = min(1.0, size / max(decoded.size))
                target_size = tuple(max(1, round(edge * factor)) for edge in decoded.size)
                with decoded.resize(target_size, Image.Resampling.LANCZOS, reducing_gap=2.0) as variant:
                    variant.info.clear()
                    with tempfile.NamedTemporaryFile(prefix=f".{size}-", suffix=".tmp", dir=destination, delete=False) as output:
                        path = Path(output.name)
                        temporary.append((path, destination / f"{size}.jpg"))
                        # 保持质量参数，省去对每个档位重新优化熵编码表的第二遍计算。
                        variant.save(output, format="JPEG", quality=85)
                        output.flush()
                        os.fsync(output.fileno())
            for path, target in temporary:
                path.replace(target)
        finally:
            for path, _ in temporary:
                path.unlink(missing_ok=True)
