import xml.etree.ElementTree as ET

import pytest

from doc_model import inline_text, parse, structure_error
from plan_cleanup import build_plan as cleanup_plan
from plan_media_inserts import build_plan, img_tag_xml
from plan_special_cleanup import build_plan as special_plan
from verify import verify


def image(token, width=100):
    return f'<img src="{token}" width="{width}" height="90"/>'


def figure(token, name, size=9):
    return (f'<figure view-type="Preview"><source token="{token}" name="{name}" '
            f'size="{size}" mime="video/mp4"/></figure>')


def test_image_xml_escapes_attributes_and_closes_height():
    img = parse('<img src="a&amp;&quot;b" width="123" height="456"/>')[0]
    assert ET.fromstring(img_tag_xml(img)).attrib == img.attrib


def test_consecutive_media_after_correct_repeated_headings():
    src = parse('<h1>同名章节</h1><h2>货架</h2><h2>货架</h2>'
                + image("a") + figure("b", "b.mp4") +
                '<h1>同名章节</h1><h2>货架</h2>' + image("c"))
    tgt = parse('<h1>同名章节</h1><h2 id="first">货架</h2><h2 id="second">货架</h2>'
                '<h1>同名章节</h1><h2 id="third">货架</h2>')
    plan = build_plan(src, tgt)
    assert plan["skipped"] == []
    first, second = plan["top_inserts"]
    assert (first["anchor"], second["anchor"]) == ("second", "third")
    assert [el.tag for el in parse(first["content"])] == ["img", "figure"]


def test_local_media_mode_emits_paths_and_embeds_mapping():
    src = parse('<h1>标题</h1>' + image("img-token") + figure("file-token", "a.mp4"))
    tgt = parse('<h1 id="h">标题</h1><p id="blank"/>')
    local = {"img-token": "/tmp/mig/img-token.png",
             "file-token": "/tmp/mig/file-token.mp4"}
    plan = build_plan(src, tgt, local)
    assert plan["skipped"] == []
    assert plan["local_media"] == local
    job, = plan["top_inserts"]
    tags = parse(job["content"])
    assert tags[0].attrib["path"] == "@/tmp/mig/img-token.png"
    assert "src" not in tags[0].attrib
    source = tags[1].find("source")
    assert source.attrib == {"path": "@/tmp/mig/file-token.mp4", "name": "a.mp4"}


def test_local_media_mode_fails_closed_when_file_missing():
    src = parse('<h1>标题</h1>' + image("img-token"))
    tgt = parse('<h1 id="h">标题</h1><p id="blank"/>')
    plan = build_plan(src, tgt, {"other-token": "/tmp/mig/other.png"})
    assert plan["skipped"]
    assert "no local file" in plan["skipped"][0]["reason"]


def test_partial_cell_inserts_only_missing_suffix():
    left = '<table><tbody><tr><td>'
    right = '</td></tr></tbody></table>'
    src = parse(left + image("source") + figure("file", "a&amp;b.mp4") + right)
    tgt = parse(left + '<p id="blank"/>' + image("copy").replace("<img ", '<img id="copy" ') + right)
    plan = build_plan(src, tgt)
    assert not plan["skipped"]
    job, = plan["cell_inserts"]
    assert job["anchor"] == "copy"
    assert job["media_count"] == 1
    source = parse(job["content"]).find("figure/source")
    assert source.attrib == {"token": "file", "name": "a&b.mp4"}


@pytest.mark.parametrize("second_width", [100, 200])
def test_ambiguous_or_non_prefix_media_never_reinserted(second_width):
    src = parse('<p>前</p>' + image("first") + image("second", second_width))
    tgt = parse('<p id="p">前</p>' + image("copy", second_width))
    plan = build_plan(src, tgt)
    assert plan["skipped"]
    assert not plan["top_inserts"]


@pytest.mark.parametrize("changed", [
    '<h2>标题</h2><p>正文</p><table><tr><td><p>X</p></td></tr></table>',
    '<h1>标题</h1><p>改写</p><table><tr><td><p>X</p></td></tr></table>',
    '<h1>标题</h1><p>正文</p><table><tr><td><p>X</p></td><td/></tr></table>',
    '<h1>标题</h1><p>正文</p><table><tr><td><p>X</p></td></tr><tr><td/></tr></table>',
    '<h1>标题</h1><p>正文</p><table><tr><td colspan="2"><p>X</p></td></tr></table>',
])
def test_structure_gate_checks_titles_text_rows_columns_and_spans(changed):
    src = parse('<h1>标题</h1><p><b>正文</b></p><table><tr><td><p>X</p></td></tr></table>')
    tgt = parse(changed)
    assert structure_error(src, tgt)
    assert build_plan(src, tgt)["skipped"]
    assert verify(src, tgt)


def test_verify_distinguishes_media_positions_order_and_metadata():
    src = parse('<h1>标题</h1>' + image("a") + image("b", 200)
                + '<p>字</p>' + figure("file", "report.mp4"))
    valid = parse('<h1>标题</h1>' + image("copy-a") + image("copy-b", 200)
                  + '<p>字</p>' + figure("copy", "report.mp4").replace(' mime="video/mp4"', ''))
    assert not verify(src, valid)
    displaced = parse('<h1>标题</h1>' + image("copy-a") + '<p>字</p>'
                      + image("copy-b", 200) + figure("copy", "report.mp4"))
    assert any("gap" in error for error in verify(src, displaced))
    swapped = parse('<h1>标题</h1>' + image("copy-b", 200) + image("copy-a")
                    + '<p>字</p>' + figure("copy", "wrong.mp4", 10))
    errors = verify(src, swapped)
    assert any("width" in error for error in errors)
    assert any("name" in error for error in errors)
    wrong_size = parse(ET.tostring(valid, encoding="unicode").removeprefix("<root>")
                       .removesuffix("</root>").replace('size="9"', 'size="10"'))
    assert any("size" in error for error in verify(src, wrong_size))


def test_verify_does_not_accept_new_image_token_with_no_metadata():
    errors = verify(parse('<p>字</p><img src="source"/>'),
                    parse('<p>字</p><img src="copy"/>'))
    assert any("no comparable media metadata" in error for error in errors)


def test_grid_cleanup_preserves_source_spacing_and_leading_text():
    src = parse('<grid><column><p>说明</p>' + image("source") + '<p/></column></grid>')
    tgt = parse('<grid><column><p id="text">说明</p><p id="blank"/>'
                + image("target").replace("<img ", '<img id="im" ') + '</column></grid>')
    plan = cleanup_plan(src, tgt)
    assert plan["problems"] == []
    assert plan["delete"] == []
    assert plan["move"] == [{"path": "topg0col0 gap 1", "p_id": "blank", "anchor_media": "im"}]
    assert verify(src, tgt)
    fixed = parse('<grid><column><p>说明</p>' + image("target") + '<p/></column></grid>')
    assert not verify(src, fixed)


def test_table_column_and_list_only_cell_keep_supported_paths():
    src = parse('<table><tbody><tr><td><grid><column>'
                + image("source") + '</column><column><p>列</p></column></grid></td><td>'
                + figure("video", "x.mp4") + '<ul><li>文字</li></ul></td></tr></tbody></table>')
    tgt = parse('<table><tbody><tr><td><grid><column><p id="blank"/></column>'
                '<column><p>列</p></column></grid></td><td>'
                '<ul><li id="item">文字</li></ul></td></tr></tbody></table>')
    plan = build_plan(src, tgt)
    assert not plan["skipped"]
    assert plan["cell_inserts"][0]["path"] == "t0r0c0g0col0 gap 0"
    replacement, = plan["manual_replaces"]
    assert replacement["block_id"] == "item"
    assert [el.tag for el in parse(replacement["content"])] == ["figure", "li"]


def test_whiteboard_is_transparent_to_structure_and_gap_alignment():
    src = parse('<h1 id="a1">一</h1><p>引言</p>'
                '<whiteboard token="wb-token" width="820" height="544"/>'
                '<h1 id="a2">二</h1>' + image("a")
                + '<p>后文</p>' + image("b", 200))
    tgt = parse('<h1 id="b1">一</h1><p>引言</p>'
                '<h1 id="b2">二</h1><p id="p2">后文</p>')
    assert structure_error(src, tgt) is None
    plan = build_plan(src, tgt)
    assert plan["skipped"] == [] and plan["manual_replaces"] == []
    first, second = plan["top_inserts"]
    assert (first["anchor"], second["anchor"]) == ("b2", "p2")
    assert [el.tag for el in parse(first["content"])] == ["img"]


def test_media_before_first_paragraph_uses_manual_paragraph_replace():
    left = '<table><tbody><tr><td>'
    right = '</td></tr></tbody></table>'
    src = parse(left + image("one") + image("two", 200) + '<p>抖音现状</p>' + right)
    tgt = parse(left + '<p id="cap">抖音现状</p>' + right)
    plan = build_plan(src, tgt)
    assert plan["skipped"] == [] and plan["cell_inserts"] == []
    job, = plan["manual_replaces"]
    assert job["block_id"] == "cap" and job["media_count"] == 2
    replaced = parse(job["content"])
    assert [el.tag for el in replaced] == ["img", "img", "p"]
    assert replaced[2].text == "抖音现状"
    assert all("id" not in el.attrib for el in replaced)


def test_special_cleanup_targets_deepest_block_once_and_preserves_escaping():
    root = parse('<table><tr><td id="cell"><ul><li id="item">起'
                 '<a href="https://example.test">链接<b>格式</b></a>'
                 '<cite type="user" user-name="A &amp; B"/>尾'
                 '</li></ul></td></tr></table>')
    job, = special_plan(root)
    assert job["block_id"] == "item"
    replacement = ET.fromstring(job["content"])
    assert replacement.find("b").text == "格式"
    assert inline_text(replacement) == "起链接格式A & B尾"
    assert job["leftover"] == []
