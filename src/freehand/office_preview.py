"""Small, offline, read-only DOCX content preview; this is not a page-layout engine."""
from __future__ import annotations

from pathlib import Path
from xml.etree import ElementTree as ET
from zipfile import BadZipFile, ZipFile

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
INPUT_MAX = 20_000_000
XML_MAX = 5_000_000
BLOCK_MAX = 10_000


class PreviewError(ValueError):
    pass


def word_preview(path: Path) -> list[dict]:
    """Return only plain text and limited formatting, never HTML or external resources."""
    try:
        if path.stat().st_size > INPUT_MAX:
            raise PreviewError("Word preview is limited to 20 MB.")
        with ZipFile(path) as archive:
            infos = archive.infolist()
            if len(infos) > 2000 or sum(i.file_size for i in infos) > 100_000_000:
                raise PreviewError("This document is too large to preview.")
            entries = [item for item in infos if item.filename == "word/document.xml"]
            if len(entries) != 1 or entries[0].file_size > XML_MAX:
                raise PreviewError("This Word document cannot be previewed.")
            with archive.open(entries[0]) as stream:
                xml = stream.read(XML_MAX + 1)
        if len(xml) > XML_MAX:
            raise PreviewError("This Word document cannot be previewed.")
        text_xml = xml.decode("utf-8-sig")
        if "<!DOCTYPE" in text_xml.upper() or "<!ENTITY" in text_xml.upper():
            raise PreviewError("This Word document cannot be previewed.")
        body = ET.fromstring(text_xml).find(W + "body")
        if body is None:
            raise PreviewError("This Word document has no readable body.")
        count = 0

        def paragraph(node):
            nonlocal count
            count += 1
            if count > BLOCK_MAX:
                raise PreviewError("This Word document has too many elements to preview.")
            style_node = node.find(f"{W}pPr/{W}pStyle")
            style = style_node.get(W + "val", "") if style_node is not None else ""
            runs = []
            for run in node.iter(W + "r"):
                count += 1
                if count > BLOCK_MAX:
                    raise PreviewError("This Word document has too many elements to preview.")
                text = "".join(part.text or "" if part.tag == W + "t" else
                               "\t" if part.tag == W + "tab" else "\n" if part.tag in (W + "br", W + "cr") else ""
                               for part in run.iter())
                props = run.find(W + "rPr")
                def enabled(tag):
                    value = props.find(W + tag) if props is not None else None
                    return value is not None and value.get(W + "val", "1").lower() not in ("0", "false", "off")
                if text:
                    runs.append({"text": text, "bold": enabled("b"), "italic": enabled("i")})
            return {"type": "paragraph", "style": style[:50], "runs": runs}

        def blocks(parent):
            nonlocal count
            result = []
            for node in parent:
                if node.tag == W + "p":
                    result.append(paragraph(node))
                elif node.tag == W + "tbl":
                    rows = []
                    for row in node.findall(W + "tr"):
                        count += 1
                        if count > BLOCK_MAX:
                            raise PreviewError("This Word document has too many elements to preview.")
                        cells = []
                        for cell in row.findall(W + "tc"):
                            count += 1
                            if count > BLOCK_MAX:
                                raise PreviewError("This Word document has too many elements to preview.")
                            cells.append([paragraph(p) for p in cell.findall(W + "p")])
                        rows.append(cells)
                    result.append({"type": "table", "rows": rows})
            return result

        return blocks(body)
    except PreviewError:
        raise
    except (OSError, ValueError, RuntimeError, BadZipFile, ET.ParseError, KeyError) as exc:
        raise PreviewError("This Word document could not be read for preview.") from exc
