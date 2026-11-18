"""Shared structural, position and metadata checks for DocxXML snapshots."""
import json
import xml.etree.ElementTree as ET
from itertools import zip_longest

MEDIA_TAGS = ("img", "figure")
BLOCK_TAGS = frozenset("""
title h1 h2 h3 h4 h5 h6 h7 h8 h9 p callout blockquote ol ul li hr
table thead tbody tfoot tr td th colgroup col grid column pre codeblock
task sheet bitable whiteboard synced_reference synced_source
""".split())
# Embedded objects this skill cannot copy across documents (for example
# whiteboards reference another object by token). They are transparent to
# structure alignment and gap planning, so a text-only target without them
# can still receive the migratable img/figure media.
NON_MIGRATABLE_TAGS = frozenset(("whiteboard",))


def read_document(path):
    with open(path, encoding="utf-8") as file:
        return json.load(file)["data"]["document"]


def parse(content):
    return ET.fromstring("<root>" + content + "</root>")


def load_root(path):
    return parse(read_document(path)["content"])


def special_tag(el):
    return el.tag == "a" or (el.tag == "cite" and el.get("type") in ("user", "doc"))


def inline_text(el, stop_at_blocks=False):
    if el.tag == "cite":
        display = el.get({"user": "user-name", "doc": "title"}.get(el.get("type"), ""))
        if display:
            return display
    parts = [el.text or ""]
    for child in el:
        if child.tag not in MEDIA_TAGS and not (stop_at_blocks and child.tag in BLOCK_TAGS):
            parts.append("\n" if child.tag == "br" else inline_text(child, stop_at_blocks))
        parts.append(child.tail or "")
    return "".join(parts)


def blank_paragraph(el):
    return el.tag == "p" and not len(el) and not (el.text or "").strip()


def structure(el):
    attrs = ()
    if el.tag in ("td", "th"):
        attrs = (el.get("rowspan", "1"), el.get("colspan", "1"))
    elif el.tag == "col":
        attrs = (el.get("span", "1"),)
    children = tuple(structure(child) for child in el
                     if child.tag in BLOCK_TAGS and not blank_paragraph(child)
                     and child.tag not in NON_MIGRATABLE_TAGS)
    return el.tag, attrs, inline_text(el, stop_at_blocks=True).strip(), children


def structure_error(src, tgt):
    def compare(left, right, path):
        if left is None or right is None or left[:3] != right[:3]:
            return f"structure mismatch at {path}"
        for index, (a, b) in enumerate(zip_longest(left[3], right[3]), 1):
            mismatch = compare(a, b, f"{path}/{(a or b)[0]}[{index}]")
            if mismatch:
                return mismatch
        return None

    mismatch = compare(structure(src), structure(tgt), "document")
    if mismatch:
        return mismatch
    source, target = containers(src), containers(tgt)
    if source.keys() != target.keys():
        return "structure mismatch in table or column containers"
    for path, parent in source.items():
        left = [structure(el) for el, _ in positions(parent) if el is not None]
        right = [structure(el) for el, _ in positions(target[path]) if el is not None]
        if left != right:
            return f"structure mismatch at {path}"
    return None


def containers(root):
    """Map writable parents, retaining the original table/grid path convention."""
    result = {"top-level": root}

    def add_grid(path, grid):
        for ci, column in enumerate(grid):
            if column.tag == "column":
                result[f"{path}col{ci}"] = column

    for ti, table in enumerate(root.iter("table")):
        rows = []
        for child in table:
            if child.tag == "tr":
                rows.append(child)
            elif child.tag in ("thead", "tbody", "tfoot"):
                rows.extend(child.findall("tr"))
        for ri, row in enumerate(rows):
            for ci, cell in enumerate(child for child in row if child.tag in ("td", "th")):
                path = f"t{ti}r{ri}c{ci}"
                result[path] = cell
                for gi, grid in enumerate(cell.findall("grid")):
                    add_grid(f"{path}g{gi}", grid)
    for gi, grid in enumerate(root.findall("grid")):
        add_grid(f"topg{gi}", grid)
    return result


def positions(container):
    """Each gap follows a non-media block, or precedes the first block."""
    gaps = [(None, [])]
    for child in container:
        if child.tag in NON_MIGRATABLE_TAGS:
            continue
        if child.tag in MEDIA_TAGS or blank_paragraph(child):
            gaps[-1][1].append(child)
        else:
            gaps.append((child, []))
    return gaps


def unsupported_media(root, mapped):
    supported = {el for parent in mapped.values() for el in parent if el.tag in MEDIA_TAGS}
    return any(el not in supported for el in root.iter() if el.tag in MEDIA_TAGS)


def media_metadata(el):
    if el.tag == "img":
        return el.get("src"), {key: el.get(key) for key in ("width", "height", "name", "size", "caption")}
    sources = el.findall("source")
    if len(sources) != 1:
        return None, {}
    source = sources[0]
    fields = {key: source.get(key) for key in ("name", "size", "mime", "width", "height")}
    return source.get("token"), fields


def media_error(src, tgt):
    if src.tag != tgt.tag:
        return f"media type differs ({src.tag} vs {tgt.tag})"
    src_token, src_fields = media_metadata(src)
    tgt_token, tgt_fields = media_metadata(tgt)
    if not src_token or not tgt_token:
        return "missing media token or invalid attachment source"
    if src.tag == "figure" and src.get("view-type", "Preview") != tgt.get("view-type", "Preview"):
        return "attachment view type differs"
    identity_fields = ("width", "height", "name", "size") if src.tag == "img" else ("name", "size")
    required_fields = ("width", "height") if src.tag == "img" else ("name", "size")
    for key, expected in src_fields.items():
        if expected and (tgt_fields.get(key) or key in required_fields):
            if expected != tgt_fields.get(key):
                return f"media {key} differs ({expected!r} vs {tgt_fields.get(key)!r})"
    if src_token != tgt_token and not any(src_fields.get(key) and tgt_fields.get(key)
                                          for key in required_fields):
        return "no comparable media metadata"
    return None


def media_sequence(gap):
    return [el for el in gap if el.tag in MEDIA_TAGS]


def blank_groups(gap):
    """Blank paragraphs before, between and after the media in one gap."""
    groups = [[]]
    for el in gap:
        if blank_paragraph(el):
            groups[-1].append(el)
        else:
            groups.append([])
    return groups


def compare_media(src, tgt, *, spacing=False):
    mismatch = structure_error(src, tgt)
    if mismatch:
        return [mismatch]
    source, target = containers(src), containers(tgt)
    if unsupported_media(src, source) or unsupported_media(tgt, target):
        return ["media in an unsupported container"]
    errors = []
    for path, parent in source.items():
        for index, ((_, left), (_, right)) in enumerate(
                zip(positions(parent), positions(target[path]))):
            location = f"{path} gap {index}"
            expected, actual = media_sequence(left), media_sequence(right)
            if len(expected) != len(actual):
                errors.append(f"{location}: expected {len(expected)} media, got {len(actual)}")
                continue
            for ordinal, (src_media, tgt_media) in enumerate(zip(expected, actual), 1):
                problem = media_error(src_media, tgt_media)
                if problem:
                    errors.append(f"{location} media {ordinal}: {problem}")
            if spacing and expected and path != "top-level":
                if list(map(len, blank_groups(left))) != list(map(len, blank_groups(right))):
                    errors.append(f"{location}: blank paragraph positions differ")
    return errors
