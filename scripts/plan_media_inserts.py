#!/usr/bin/env python3
"""Build a position-aligned media insert plan from two lark-cli docs +fetch JSON files.

Media covers both images (<img src="token"/>) and video/file attachments
(<figure view-type="Preview"><source token=".." name=".."/></figure>).

Usage:
  python3 plan_media_inserts.py --src source.json --tgt target.json --out plan.json

Each input JSON is the raw stdout of:
  lark-cli docs +fetch --doc <url> --detail full --as user
The script compares leaf containers (table cells, top-level grid columns) and
top-level blocks, and emits:
  cell_inserts    : block_insert_after jobs (empty-<p> anchor exists in target)
  top_inserts     : top-level block_insert_after jobs, section-aware anchors
  manual_replaces : containers without a <p> anchor (e.g. <ul>-only cells);
                    block_replace on the first <li> with media prepended
  warnings        : signature mismatches that need human confirmation before writing
  skipped         : unmatched source media
"""
import argparse
import copy
import json
import xml.etree.ElementTree as ET
from xml.sax.saxutils import escape

MEDIA_TAGS = ("img", "figure")


def load_content(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)["data"]["document"]["content"]


def parse(content):
    return ET.fromstring("<root>" + content + "</root>")


def leaf_containers(root):
    """Map stable path key -> leaf element (table cell or top-level grid column)."""
    out = {}
    for ti, table in enumerate(root.iter("table")):
        for ri, tr in enumerate(table.iter("tr")):
            for ci, td in enumerate(list(tr.iter("td"))):
                grids = [c for c in td if c.tag == "grid"]
                if grids:
                    for gi, grid in enumerate(grids):
                        for coli, col in enumerate(grid):
                            out[f"t{ti}r{ri}c{ci}g{gi}col{coli}"] = col
                else:
                    out[f"t{ti}r{ri}c{ci}"] = td
    # Top-level grids (direct children of the document root, outside tables)
    for gi, grid in enumerate(c for c in list(root) if c.tag == "grid"):
        for coli, col in enumerate(list(grid)):
            out[f"topg{gi}col{coli}"] = col
    return out


def parent_map(root):
    return {child: p for p in root.iter() for child in list(p)}


def row_label(container, parents):
    """First-cell text of the enclosing table row, used as an alignment signature."""
    cur = container
    while cur in parents and parents[cur].tag != "tr":
        cur = parents[cur]
    tr_el = parents.get(cur)
    if tr_el is None:
        return None
    first = next((c for c in list(tr_el) if c.tag in ("td", "th")), None)
    return "".join(first.itertext()).strip() if first is not None else None


def attr(value):
    """Escape a value for use inside an XML double-quoted attribute."""
    return escape(str(value), {'"': "&quot;", "'": "&apos;"})


def media_blocks(container):
    """Direct img/figure children in document order."""
    return [c for c in container if c.tag in MEDIA_TAGS]


def img_tag_xml(img):
    token = img.get("src")
    if not token:
        raise ValueError(f"img missing src token: {img.attrib}")
    attrs = f'src="{attr(token)}"'
    if img.get("width"):
        attrs += f' width="{attr(img.get("width"))}"'
    if img.get("height"):
        attrs += f' height="{attr(img.get("height"))}'
    return f"<img {attrs}/>"


def figure_tag_xml(fig):
    source = fig.find("source")
    if source is None or not source.get("token"):
        raise ValueError(f"figure missing source token: {ET.tostring(fig, encoding='unicode')[:200]}")
    view = fig.get("view-type", "Preview")
    name = source.get("name") or ""
    return (f'<figure view-type="{attr(view)}">'
            f'<source token="{attr(source.get("token"))}" name="{attr(name)}"/>'
            f'</figure>')


def media_tag_xml(el):
    if el.tag == "img":
        return img_tag_xml(el)
    if el.tag == "figure":
        return figure_tag_xml(el)
    raise ValueError(f"unsupported media tag: {el.tag}")


def strip_ids(el):
    el.attrib.pop("id", None)
    for child in list(el):
        strip_ids(child)


def top_sequence_index(root):
    """Section-aware index: (h1 section, tag, text, ordinal-in-section) -> element."""
    section = ""
    counters = {}
    index = {}
    for el in list(root):
        if el.tag == "h1":
            section = "".join(el.itertext()).strip()
        text = "".join(el.itertext()).strip()
        base = (section, el.tag, text)
        ordi = counters.get(base, 0)
        counters[base] = ordi + 1
        index[(section, el.tag, text, ordi)] = el
    return index


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", required=True)
    ap.add_argument("--tgt", required=True)
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    src_root = parse(load_content(args.src))
    tgt_root = parse(load_content(args.tgt))
    src_leaves = leaf_containers(src_root)
    tgt_leaves = leaf_containers(tgt_root)
    src_parents, tgt_parents = parent_map(src_root), parent_map(tgt_root)

    cell_inserts, top_inserts, manual_replaces, skipped, warnings = [], [], [], [], []

    # 1. Media inside table cells / grid columns (including top-level grid columns)
    for path, scont in src_leaves.items():
        media = media_blocks(scont)
        if not media:
            continue
        tcont = tgt_leaves.get(path)
        if tcont is None:
            skipped.append({"path": path, "reason": "target container missing"})
            continue
        # Idempotent: skip when target already holds at least as many media blocks
        if len(media_blocks(tcont)) >= len(media):
            continue
        # Alignment guard: row labels must agree for table cells
        s_label, t_label = row_label(scont, src_parents), row_label(tcont, tgt_parents)
        if s_label is not None and t_label is not None and s_label != t_label:
            warnings.append({"path": path,
                             "reason": f"row label mismatch src={s_label[:20]!r} tgt={t_label[:20]!r}"})
        anchor = next((c.get("id") for c in tcont if c.tag == "p" and c.get("id")), None)
        media_xml = "".join(media_tag_xml(m) for m in media)
        if anchor:
            cell_inserts.append({
                "path": path, "anchor": anchor,
                "content": media_xml, "media_count": len(media),
            })
            continue
        # No <p> anchor: fall back to block_replace on the first identified <li>
        first_li = next((c for c in tcont.iter("li") if c.get("id")), None)
        if first_li is None:
            skipped.append({"path": path, "reason": "no paragraph or li anchor in target"})
            continue
        li_copy = copy.deepcopy(first_li)
        strip_ids(li_copy)
        manual_replaces.append({
            "path": path,
            "block_id": first_li.get("id"),
            "content": media_xml + ET.tostring(li_copy, encoding="unicode"),
            "media_count": len(media),
            "note": "ul-only cell; media prepended before first li, verify final order",
        })

    # 2. Top-level media with section-aware (h1 + tag + text + ordinal) anchors.
    # Plain text signatures collapse same-named h2 blocks (e.g. repeated 货架/商品详情页).
    src_index, tgt_index = top_sequence_index(src_root), top_sequence_index(tgt_root)
    tgt_global = {(tag, text, ordi): el
                  for (_section, tag, text, ordi), el in tgt_index.items()}
    src_top, tgt_top = list(src_root), list(tgt_root)

    occupied = set()
    for j, c in enumerate(tgt_top):
        if c.tag in MEDIA_TAGS and j > 0:
            prev = tgt_top[j - 1]
            for key, el in tgt_index.items():
                if el is prev:
                    occupied.add(key)
                    break

    section = ""
    counters = {}
    for idx, child in enumerate(src_top):
        if child.tag == "h1":
            section = "".join(child.itertext()).strip()
        if child.tag not in MEDIA_TAGS or idx == 0:
            if child.tag in MEDIA_TAGS and idx == 0:
                skipped.append({"path": "top-level", "reason": "media is first block, no anchor"})
            continue
        prev = src_top[idx - 1]
        prev_text = "".join(prev.itertext()).strip()
        base = (section, prev.tag, prev_text)
        ordi = counters.get(base, 0)
        counters[base] = ordi + 1
        key = (section, prev.tag, prev_text, ordi)
        if key in occupied:
            continue  # target already has media after this exact anchor
        anchor_el = tgt_index.get(key)
        if anchor_el is None:  # section missing in target: global fallback + warning
            anchor_el = tgt_global.get((prev.tag, prev_text, ordi))
            if anchor_el is not None:
                warnings.append({"path": "top-level",
                                 "reason": f"section {section[:16]!r} missing, global fallback anchor used"})
        if anchor_el is None or not anchor_el.get("id"):
            skipped.append({"path": "top-level",
                            "reason": f"anchor not found for {prev.tag} {prev_text[:20]!r}"})
            continue
        top_inserts.append({
            "label": f"top-after:{prev_text[:20]}",
            "section": section,
            "anchor": anchor_el.get("id"),
            "content": media_tag_xml(child),
            "media_count": 1,
        })

    plan = {
        "cell_inserts": cell_inserts,
        "top_inserts": top_inserts,
        "manual_replaces": manual_replaces,
        "warnings": warnings,
        "skipped": skipped,
    }
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(plan, f, ensure_ascii=False, indent=2)

    n_cell = sum(p["media_count"] for p in cell_inserts)
    n_manual = sum(p["media_count"] for p in manual_replaces)
    print(f"cell/grid inserts: {len(cell_inserts)} containers, {n_cell} media blocks")
    print(f"top-level inserts: {len(top_inserts)} media blocks")
    print(f"manual replaces:   {len(manual_replaces)} containers, {n_manual} media blocks")
    print(f"warnings: {len(warnings)}")
    for w in warnings:
        print("  WARN", w)
    print(f"skipped: {len(skipped)}")
    for s in skipped:
        print("  SKIP", s)
    if warnings:
        print("NOTE: resolve warnings (or confirm them) before running the batch.")


if __name__ == "__main__":
    main()
