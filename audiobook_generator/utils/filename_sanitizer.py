import hashlib
import os
import re
import unicodedata
from dataclasses import dataclass
from string import Formatter

_UNSAFE_LITERAL = re.compile(r"[/\\\x00-\x1f\x7f-\x9f]|\.\.")
_UNSAFE_VALUE = re.compile(r'[<>:"/\\|?*\x00-\x1f\x7f-\x9f]+')


def _detect_name_max(path):
    """Return NAME_MAX for filesystem containing path, or sane default."""
    directory = path if os.path.isdir(path) else os.path.dirname(path) or "."
    try:
        name_max = os.pathconf(directory, "PC_NAME_MAX")
        if isinstance(name_max, int) and name_max >= 64:
            return name_max
    except (OSError, AttributeError, ValueError):
        pass
    return 255


def _sanitize_base_name(name):
    """Normalize and sanitize text for use in filename (no extension)."""
    if not name:
        return ""

    # Unicode normalize
    name = unicodedata.normalize("NFKC", name)

    # Replace path separators and control chars
    forbidden = set('<>:"/\\|?*\n\r\t')
    sanitized_chars = []
    for ch in name:
        if ch in forbidden:
            sanitized_chars.append("_")
        else:
            # On Windows, also avoid names ending with space or dot, handle later
            sanitized_chars.append(ch)

    sanitized = "".join(sanitized_chars)

    sanitized = " ".join(sanitized.split())
    sanitized = sanitized.replace(" ", "_")
    sanitized = sanitized.strip(" .")

    return sanitized or "untitled"


def make_safe_filename(
    title, idx, output_dir, ext, reserve=16, collision_check=True
):
    """
    Build filesystem-safe filename for given title and chapter index.

    - Uses NAME_MAX (if available) for output_dir.
    - Produces cross-platform safe filenames.
    - Truncates by UTF-8 bytes to respect filesystem limits.
    - Adds a short hash on truncation for stability.
    - Raises RuntimeError on collision if collision_check is True.
    """
    if not ext:
        raise ValueError("Extension must be non-empty")
    if not ext.startswith("."):
        ext = "." + ext

    name_max = _detect_name_max(output_dir)

    if idx is None:
        base = _sanitize_base_name(title)
        prefix = "_" if _is_windows_device_name(base) else ""
    else:
        prefix = f"{idx:04d}_"
        normalized = unicodedata.normalize("NFKC", title or "")
        words = re.sub(r"[^\w\s]", "", _UNSAFE_VALUE.sub(" ", normalized))
        base = re.sub(r"[\s_]+", "_", words).strip("_") or "untitled"

    # Use real or typical filename length limit
    effective_name_max = max(64, min(name_max, 255))

    prefix_bytes = prefix.encode("utf-8")
    ext_bytes = ext.encode("utf-8")

    if len(prefix_bytes) + len(ext_bytes) + 8 >= effective_name_max:
        raise RuntimeError(
            "Cannot construct safe filename: prefix and extension are too long "
            "for filesystem limits."
        )

    max_base_bytes = effective_name_max - len(prefix_bytes) - len(ext_bytes) - reserve
    if max_base_bytes <= 0:
        raise RuntimeError(
            "Cannot construct safe filename: no space left for base name "
            "under filesystem limits."
        )

    base_bytes = base.encode("utf-8")
    short_base = base[:60] if idx is not None else base
    if short_base == base and len(base_bytes) <= max_base_bytes:
        return prefix + base + ext

    truncated_bytes = short_base.encode("utf-8")[:max_base_bytes]
    truncated_base = truncated_bytes.decode("utf-8", errors="ignore").rstrip("._- ")
    if not truncated_base:
        truncated_base = "chapter"

    h = hashlib.sha1(base_bytes).hexdigest()[:8]
    candidate = f"{prefix}{truncated_base}_{h}{ext}"

    if len(candidate.encode("utf-8")) > effective_name_max:
        minimal = f"{prefix}{h}{ext}"
        if len(minimal.encode("utf-8")) > effective_name_max:
            raise RuntimeError(
                "Cannot construct safe filename: even minimal hashed name exceeds "
                "filesystem limits."
            )
        candidate = minimal

    if collision_check:
        full_path = os.path.join(output_dir, candidate)
        if os.path.exists(full_path):
            raise RuntimeError(
                f"Filename collision detected for '{full_path}'. Adjust make_safe_filename "
                "strategy."
            )

    return candidate


def _template_value(value):
    value = unicodedata.normalize("NFKC", value or "").strip()
    if value in ("", ".", ".."):
        return ""
    value = re.sub(r"\.{2,}", " ", value)
    return " ".join(_UNSAFE_VALUE.sub("_", value).split()).strip(" ._") or "untitled"


def render_filename_template(template, *, idx, title, book_title, author, max_bytes=255):
    """Render only simple fields. Never pass user-supplied expressions to format()."""
    fields = {"idx": idx, "title": title, "book_title": book_title, "author": author}
    parts = []
    for literal, field, spec, conversion in Formatter().parse(template):
        literal = unicodedata.normalize("NFKC", literal)
        if _UNSAFE_LITERAL.search(literal):
            raise ValueError("filename_template must not contain path separators, controls or '..'")
        parts.append(literal)
        if field is None:
            continue
        if field not in fields or conversion is not None:
            raise ValueError(f"Invalid filename_template field: {field!r}")
        if spec and (field != "idx" or not re.fullmatch(r"0?(?:[1-9]|1[0-2])d", spec)):
            raise ValueError("Only idx accepts a decimal width from 1 to 12, e.g. {idx:04d}")
        parts.append(format(idx, spec) if field == "idx" else _template_value(fields[field]))

    name = unicodedata.normalize("NFKC", "".join(parts))
    name = re.sub(r'[<>:"|?*]', "_", name).strip().rstrip(" .")
    _validate_stem(name)
    encoded = name.encode("utf-8")
    if len(encoded) > max_bytes:
        name = encoded[:max_bytes].decode("utf-8", "ignore").rstrip(" .")
        _validate_stem(name)
    return name


def _is_windows_device_name(name):
    device = name.partition(".")[0].rstrip().upper()
    return re.fullmatch(r"CON|CONIN\$|CONOUT\$|PRN|AUX|NUL|COM[1-9]|LPT[1-9]", device) is not None


def _validate_stem(name):
    if _UNSAFE_LITERAL.search(name):
        raise ValueError("Unsafe filename component")
    if not name or _is_windows_device_name(name):
        raise ValueError(f"Empty or reserved filename: {name!r}")


@dataclass(frozen=True)
class ChapterPaths:
    audio: str
    text: str


def plan_chapter_paths(chapters, output_dir, extension, template, book_title, author, m4b_filename=None):
    """Check final names across the entire spine before any output is written."""
    seen = {}
    paths = {}
    extensions = (extension, "txt")
    longest_ext = max(extensions, key=len)
    budget = min(255, _detect_name_max(output_dir)) - len(longest_ext) - 1
    reserved = {"cover"}
    if m4b_filename:
        reserved.update((m4b_filename.casefold(), os.path.splitext(m4b_filename)[0].casefold()))

    for chapter in chapters:
        idx = chapter.idx
        if template is None:
            filename = make_safe_filename(chapter.display_title, idx, output_dir, longest_ext,
                                          collision_check=False)
            stem = os.path.splitext(filename)[0]
        else:
            stem = render_filename_template(
                template, idx=idx, title=chapter.display_title,
                book_title=book_title, author=author, max_bytes=budget,
            )
            if stem.casefold() in reserved or stem.casefold().startswith("cover."):
                raise ValueError(f"Filename collision with reserved output: {stem}")

        names = [f"{stem}.{ext}" for ext in extensions]
        for name in names:
            key = name.casefold()
            if key in seen:
                raise ValueError(f"Filename collision between chapters {seen[key]} and {idx}: {name}")
            seen[key] = idx
        paths[idx] = ChapterPaths(*(os.path.join(output_dir, name) for name in names))
    return paths
