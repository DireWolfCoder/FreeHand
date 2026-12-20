"""Offline, bounded DOCX previews through the existing authorized file-preview path."""
from __future__ import annotations

from pathlib import Path
import warnings
from zipfile import ZIP_DEFLATED, ZipFile

import pytest

from freehand import office_preview, server

NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"


def document(body: str) -> bytes:
    return f'<w:document xmlns:w="{NS}"><w:body>{body}</w:body></w:document>'.encode()


def write_document(path: Path, xml: bytes, **entries: bytes) -> None:
    with ZipFile(path, "w", compression=ZIP_DEFLATED) as archive:
        archive.writestr("word/document.xml", xml)
        for name, data in entries.items():
            archive.writestr(name, data)


def test_word_preview_returns_text_styles_and_tables_without_html(tmp_path):
    path = tmp_path / "review.docx"
    write_document(path, document(
        '<w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr>'
        '<w:r><w:rPr><w:b/></w:rPr><w:t>&lt;script&gt;alert(1)&lt;/script&gt;</w:t></w:r></w:p>'
        '<w:tbl><w:tr><w:tc><w:p><w:r><w:rPr><w:i/></w:rPr><w:t>cell</w:t></w:r></w:p>'
        '</w:tc></w:tr></w:tbl>'))
    before = path.read_bytes()
    info = server.file_preview(path)
    assert info["kind"] == "docx"
    assert info["blocks"][0]["style"] == "Heading1"
    assert info["blocks"][0]["runs"][0] == {
        "text": "<script>alert(1)</script>", "bold": True, "italic": False}
    assert info["blocks"][1]["rows"][0][0][0]["runs"][0]["text"] == "cell"
    assert info["blocks"][1]["rows"][0][0][0]["runs"][0]["italic"] is True
    assert path.read_bytes() == before


@pytest.mark.parametrize("xml", [
    b"not xml",
    b'<!DOCTYPE x [<!ENTITY x "boom">]>' + document("<w:p/>"),
    document("<w:p/>").replace(b"<w:body>", b"<w:other>").replace(b"</w:body>", b"</w:other>"),
])
def test_malformed_or_active_xml_is_refused(tmp_path, xml):
    path = tmp_path / "bad.docx"
    write_document(path, xml)
    with pytest.raises(server.ApiError) as caught:
        server.file_preview(path)
    assert caught.value.status == 415
    assert caught.value.payload["file"]["path"] == str(path)


def test_bad_zip_and_duplicate_document_parts_are_refused(tmp_path):
    path = tmp_path / "bad.docx"
    path.write_bytes(b"not a zip")
    with pytest.raises(server.ApiError) as caught:
        server.file_preview(path)
    assert caught.value.status == 415
    entries = [("word/document.xml", document("<w:p/>")),
               ("word/document.xml", document("<w:p><w:r><w:t>duplicate</w:t></w:r></w:p>"))]
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", UserWarning)  # the duplicate name is the malformed input under test
        with ZipFile(path, "w") as archive:
            for name, data in entries:
                archive.writestr(name, data)
    with pytest.raises(server.ApiError):
        server.file_preview(path)


def test_archive_and_xml_limits_are_enforced_before_parsing(tmp_path, monkeypatch):
    path = tmp_path / "large.docx"
    with path.open("wb") as stream:
        stream.truncate(office_preview.INPUT_MAX + 1)
    with pytest.raises(office_preview.PreviewError, match="limited to 20 MB"):
        office_preview.word_preview(path)
    write_document(path, document("<w:p/>"))
    monkeypatch.setattr(office_preview, "XML_MAX", 20)
    with pytest.raises(office_preview.PreviewError):
        office_preview.word_preview(path)
    monkeypatch.setattr(office_preview, "XML_MAX", 5_000_000)
    monkeypatch.setattr(office_preview, "BLOCK_MAX", 1)
    write_document(path, document("<w:p/><w:p/>"))
    with pytest.raises(office_preview.PreviewError, match="too many elements"):
        office_preview.word_preview(path)


def test_other_office_types_keep_existing_fallback(tmp_path):
    path = tmp_path / "workbook.xlsx"
    path.write_bytes(b"example")
    with pytest.raises(server.ApiError) as caught:
        server.file_preview(path)
    assert caught.value.status == 415
    assert "no inline preview" in str(caught.value)
