"""Private ingress, bounded EPUB validation and descriptor-based output access."""

import hashlib
import io
import os
import posixpath
import re
import stat
import unicodedata
import zipfile
from datetime import datetime
from pathlib import Path, PurePosixPath
from urllib.parse import unquote, urlsplit
from uuid import uuid4

from lxml import etree
from python_multipart.multipart import MultipartParser, parse_options_header
from starlette.concurrency import run_in_threadpool

from audiobook_generator.core.cover_image import CoverImage

from .models import Problem


def validate_output_subdir(label):
    if (
        not label
        or label.startswith(".")
        or label != label.strip()
        or label.endswith(".")
        or ".." in label
        or re.search(r'[<>:"/\\|?*\x00-\x1f\x7f-\x9f]', label)
        or re.fullmatch(
            r"(?i)(CON|CONIN\$|CONOUT\$|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])",
            label.split(".")[0].rstrip(),
        )
        or len(label.encode()) > 200
    ):
        raise Problem(422, "invalid_output_subdir", "output_subdir")
    return label


def canonical(label):
    return unicodedata.normalize("NFC", label).casefold()


def reserve(config, label):
    root = config.output_root
    name = validate_output_subdir(
        label
        if label is not None
        else datetime.now().strftime("%Y-%m-%d_%H-%M-%S_") + uuid4().hex[:12]
    )
    folder = root / name
    protected = [config.data_dir, config.static_dir]
    if models := os.getenv("PIPER_MODEL_DIR"):
        protected.append(Path(models).resolve())
    if any(
        p.is_relative_to(folder) or folder.is_relative_to(p) for p in protected
    ) or any(canonical(p.name) == canonical(name) for p in root.iterdir()):
        raise Problem(409, "output_conflict")
    try:
        folder.mkdir(mode=0o700)
    except FileExistsError:
        raise Problem(409, "output_conflict") from None
    nonce = uuid4().hex
    try:
        (folder / ".eta_owner").write_text(nonce)
    except OSError:
        (folder / ".eta_owner").unlink(missing_ok=True)
        folder.rmdir()
        raise
    return folder, nonce


def open_verified_file(root, rel_name):
    """Pin the directory and open a single regular, non-linked file beneath it."""
    name = str(rel_name)
    if not name or name in (".", "..") or any(c in name for c in "/\\:\x00"):
        raise Problem(410, "unsafe_file")
    try:
        directory = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            fd = os.open(
                name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory
            )
        finally:
            os.close(directory)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise Problem(410, "unsafe_file")
            return os.fdopen(fd, "rb")
        except BaseException:
            os.close(fd)
            raise
    except OSError:
        raise Problem(410, "file_unavailable") from None


def verify_owner(folder, nonce):
    try:
        with open_verified_file(folder, ".eta_owner") as f:
            if f.read(64) != nonce.encode():
                raise Problem(409, "ownership_conflict")
        if any(
            p.is_symlink()
            or not (
                p.is_file()
                and p.stat().st_nlink == 1
                # A killed core worker may leave its TemporaryDirectory.
                # Never traverse, adopt or delete it.
                or p.is_dir()
                and re.fullmatch(r"tmp[a-z0-9_]{8}", p.name)
            )
            for p in folder.iterdir()
        ):
            raise Problem(409, "unsafe_output")
    except (OSError, Problem):
        raise Problem(409, "unsafe_output") from None


def checked_file(folder, name, sha):
    file = open_verified_file(folder, name)
    try:
        if hashlib.file_digest(file, "sha256").hexdigest() != sha:
            raise Problem(410, "artifact_replaced")
        file.seek(0)
        return file
    except BaseException:
        file.close()
        raise


async def receive_upload(request, target, limit):
    media, params = parse_options_header(request.headers.get("content-type", ""))
    boundary = params.get(b"boundary")
    if media != b"multipart/form-data" or not boundary or len(boundary) > 200:
        raise Problem(415, "multipart_required")
    digest = hashlib.sha256()
    size = total = parts = 0
    complete = False
    field = bytearray()
    value = bytearray()
    disposition = None
    header_bytes = 0

    def begin():
        nonlocal parts
        parts += 1
        if parts != 1:
            raise Problem(422, "one_file_required")

    def collect(target):
        def header(data, start, end):
            nonlocal header_bytes
            header_bytes += end - start
            if header_bytes > 8192:
                raise Problem(413, "headers_too_large")
            target.extend(data[start:end])

        return header

    def end_header():
        nonlocal disposition
        if field.lower() == b"content-disposition":
            if disposition is not None:
                raise Problem(422, "duplicate_disposition")
            disposition = parse_options_header(bytes(value))
        field.clear()
        value.clear()

    def validate():
        if (
            not disposition
            or disposition[0] != b"form-data"
            or disposition[1].get(b"name") != b"file"
            or b"filename" not in disposition[1]
        ):
            raise Problem(422, "file_required")

    def write(data, start, end):
        nonlocal size
        size += end - start
        if size > limit:
            raise Problem(413, "upload_too_large")
        chunk = memoryview(data)[start:end]
        digest.update(chunk)
        stream.write(chunk)

    def finish():
        nonlocal complete
        complete = True

    parser = MultipartParser(
        boundary,
        {
            "on_part_begin": begin,
            "on_header_field": collect(field),
            "on_header_value": collect(value),
            "on_header_end": end_header,
            "on_headers_finished": validate,
            "on_part_data": write,
            "on_end": finish,
        },
    )
    with target.open("xb") as stream:
        try:
            async for chunk in request.stream():
                total += len(chunk)
                if total > limit + 65536:
                    raise Problem(413, "upload_too_large")
                await run_in_threadpool(parser.write, chunk)
            parser.finalize()
        except ValueError:
            raise Problem(422, "invalid_multipart") from None
    if not complete or not size:
        raise Problem(422, "invalid_upload")
    return size, digest.hexdigest()


def preflight(path):
    with zipfile.ZipFile(path) as book:
        if len(book.infolist()) > 10000:
            raise ValueError("entry count")
        seen = set()
        total = 0
        for item in book.infolist():
            name = item.filename
            if (
                name in seen
                or item.flag_bits & 1
                or name.startswith("/")
                or "\\" in name
                or ":" in name
                or ".." in PurePosixPath(name).parts
                or item.orig_filename != name
                or stat.S_ISLNK(item.external_attr >> 16)
                or item.file_size > 64 << 20
                or item.file_size > max(1, item.compress_size) * 300
            ):
                raise ValueError("unsafe entry")
            seen.add(name)
            total += item.file_size
            if total > 512 << 20:
                raise ValueError("expanded size")
            data = book.read(item)
            if len(data) != item.file_size or b"<!ENTITY" in data.replace(b"\0", b""):
                raise ValueError("unsafe content")

        def xml(name):
            return etree.fromstring(
                book.read(name),
                parser=etree.XMLParser(
                    resolve_entities=False, no_network=True, load_dtd=False
                ),
            )

        container = xml("META-INF/container.xml")
        # EbookLib reads the last matching package, including in multi-rendition books.
        roots = container.findall(
            ".//{urn:oasis:names:tc:opendocument:xmlns:container}rootfile"
            "[@media-type='application/oebps-package+xml']"
        )
        if etree.QName(container).localname != "container" or not roots:
            raise ValueError("invalid container")
        opf = posixpath.normpath(roots[-1].attrib["full-path"])
        package = xml(opf)
        refs = package.findall("./{*}spine/{*}itemref")
        manifest = package.findall("./{*}manifest/{*}item")
        hrefs = {item.get("id"): item.get("href") for item in manifest}
        if len(hrefs) != len(manifest) or None in hrefs:
            raise ValueError("invalid manifest")

        def spine_member(ref):
            href = hrefs.get(ref.get("idref"))
            if not href:
                return False
            parts = urlsplit(href)
            path = posixpath.normpath(
                posixpath.join(posixpath.dirname(opf), unquote(parts.path))
            )
            return not parts.scheme and not parts.netloc and path in seen

        if (
            etree.QName(package).localname != "package"
            or not 1 <= len(refs) <= 5000
            or any(not spine_member(r) for r in refs)
        ):
            raise ValueError("invalid spine")


def safe_cover(cover):
    """Decode once, strip metadata and re-encode a single bounded raster."""
    if not cover or len(cover.data) > 8 << 20:
        return None
    from PIL import Image

    try:
        with Image.open(
            io.BytesIO(cover.data), formats=["JPEG", "PNG", "GIF", "WEBP"]
        ) as image:
            if (
                image.width * image.height > 12000000
                or getattr(image, "n_frames", 1) != 1
            ):
                return None
            output = io.BytesIO()
            rgb = image.convert("RGB")
            rgb.info.clear()
            rgb.save(output, "JPEG", quality=90)
            if output.tell() <= 8 << 20:
                return CoverImage(output.getvalue(), "image/jpeg")
    except Exception:
        return None
    return None


def validate_previous(folder, nonce, previous):
    verify_owner(folder, nonce)
    manifest = folder / ".eta_manifest.json"
    if previous:
        try:
            with checked_file(folder, manifest.name, previous):
                pass
        except Problem:
            raise Problem(409, "manifest_conflict") from None
    elif any(p.name not in {".eta_owner", ".eta.lock"} for p in folder.iterdir()):
        raise Problem(409, "manifest_conflict")
