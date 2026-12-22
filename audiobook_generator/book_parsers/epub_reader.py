"""Narrow recovery for EbookLib's missing ZIP member errors."""

import logging
import posixpath
from urllib.parse import unquote, urlsplit
from zipfile import BadZipFile, ZipFile

from ebooklib import epub
from lxml import etree

from audiobook_generator.core.diagnostics import InvalidEpubError

logger = logging.getLogger(__name__)


def _member(path):
    path = unquote(path, errors="strict")
    if (not path or path.startswith("/") or "\\" in path or ".." in path.split("/")
            or urlsplit(path).scheme or any(c in path for c in "?#\0")):
        raise ValueError(f"Unsafe EPUB path: {path!r}")
    return posixpath.normpath(path)


def _xml(archive, path):
    parser = etree.XMLParser(load_dtd=False, resolve_entities=False, no_network=True)
    root = etree.fromstring(archive.read(path), parser)
    if root.getroottree().docinfo.doctype:
        raise ValueError(f"Unexpected DTD in {path}")
    return root


def _decorative(path, mime):
    ext = posixpath.splitext(path)[1].lower()
    if ext in {".html", ".htm", ".xhtml", ".xml", ".svg", ".ncx", ".opf"}:
        return False
    if mime in ("", "application/octet-stream"):
        return ext in {".css", ".ttf", ".otf", ".woff", ".woff2"}
    return mime in {"text/css", "application/vnd.ms-opentype"} or mime.startswith(("font/", "application/font-"))


def _verified_missing(archive, error):
    members = set(archive.namelist())
    if len(members) != len(archive.namelist()):
        raise ValueError("Duplicate ZIP members")
    container = _xml(archive, "META-INF/container.xml")
    roots = container.findall(".//{*}rootfile")
    if len(roots) != 1:
        raise ValueError("Expected one EPUB rootfile")
    # EbookLib reads full-path literally, unlike manifest hrefs. Validate
    # encoded traversal too, but never inspect a different, decoded package.
    raw_opf = roots[0].get("full-path", "")
    _member(raw_opf)
    opf = posixpath.normpath(raw_opf)
    package = _xml(archive, opf)
    spines = package.findall("./{*}spine")
    manifests = package.findall("./{*}manifest")
    if len(spines) != 1 or len(manifests) != 1:
        raise ValueError("Expected one OPF manifest and spine")
    spine = spines[0]
    # EbookLib treats every child as a spine entry, even in malformed OPFs.
    references = {ref.get("idref") for ref in spine}
    directory = posixpath.dirname(opf)
    remapped = {}
    ids, paths, missing = set(), set(), set()
    for item in manifests[0].findall("./{*}item"):
        uid = item.get("id")
        href = item.get("href", "")
        mime = item.get("media-type", "").lower()
        navigation = ("nav" in item.get("properties", "").split()
                      or mime == "application/x-dtbncx+xml" or uid == spine.get("toc"))
        if href.startswith("/") and uid not in references and not navigation:
            # EbookLib drops the OPF directory for absolute hrefs. Only retry
            # a missing lookup when we can supply an existing, safe member.
            relative = _member(href[1:])
            key = "/" + relative
            path = posixpath.join(directory, relative)
            if path not in members:
                path = relative
            if path not in members or key in members:
                raise ValueError(f"Cannot safely remap EPUB asset {href}")
            remapped[key] = path
        else:
            path = posixpath.join(directory, _member(href))
        if not uid or uid in ids or path in paths:
            raise ValueError(f"Missing or duplicate manifest id/path: {uid} ({path})")
        ids.add(uid)
        paths.add(path)
        if path in members:
            continue
        if uid in references or navigation or not _decorative(path, mime):
            kind = "spine document" if uid in references else "manifest item"
            raise ValueError(f"Missing {kind} {path} ({mime or 'unknown type'})")
        missing.add(path)
    if references - ids:
        raise ValueError(f"Dangling spine idref: {references - ids}")
    # Compare with the running Python version's actual missing-member error.
    for path in missing | remapped.keys():
        try:
            archive.getinfo(path)
        except KeyError as absent:
            if error.args == absent.args:
                return missing, remapped
    raise ValueError(f"Unverified missing EPUB member: {error}")


def read_book(path):
    options = {"ignore_ncx": True}
    try:
        return epub.read_epub(path, options)
    except KeyError as original:
        try:
            with ZipFile(path) as archive:
                missing, remapped = _verified_missing(archive, original)
        except (BadZipFile, OSError, KeyError, ValueError, etree.XMLSyntaxError) as exc:
            raise InvalidEpubError(f"Cannot read EPUB ({original}): {exc}. Repair or re-export the EPUB.") from original

        class DecorativeAssetReader(epub.EpubReader):
            def read_file(self, name):
                key = posixpath.normpath(name)
                if key in remapped:
                    target = remapped[key]
                    logger.warning("Remapping leading-slash non-spine EPUB asset %s to %s", name, target)
                    return super().read_file(target)
                if key in missing:
                    logger.warning("Missing non-spine EPUB asset %s, using empty content", name)
                    return b""
                return super().read_file(name)

        reader = DecorativeAssetReader(path, options)
        book = reader.load()
        reader.process()
        return book
