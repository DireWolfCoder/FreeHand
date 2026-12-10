"""Offline checks for the local Word-preview prototype."""
import tempfile
import unittest
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from freehand import office_preview, server

NS = 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'


def document(body):
    return f'<w:document xmlns:w="{NS}"><w:body>{body}</w:body></w:document>'.encode()


class WordPreviewTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / 'test.docx'

    def tearDown(self):
        self.temp.cleanup()

    def write(self, xml):
        with ZipFile(self.path, 'w', compression=ZIP_DEFLATED) as z:
            z.writestr('word/document.xml', xml)

    def test_text_styles_table_and_no_html(self):
        self.write(document('<w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr>'
                            '<w:r><w:rPr><w:b/></w:rPr><w:t>&lt;script&gt;</w:t></w:r></w:p>'
                            '<w:tbl><w:tr><w:tc><w:p><w:r><w:t>cell</w:t></w:r></w:p>'
                            '</w:tc></w:tr></w:tbl>'))
        info = server.file_preview(self.path)
        self.assertEqual(info['kind'], 'docx')
        self.assertEqual(info['blocks'][0]['style'], 'Heading1')
        self.assertEqual(info['blocks'][0]['runs'][0], {'text': '<script>', 'bold': True, 'italic': False})
        self.assertEqual(info['blocks'][1]['rows'][0][0][0]['runs'][0]['text'], 'cell')

    def test_bad_zip_and_entity_are_refused(self):
        self.path.write_bytes(b'not a document')
        with self.assertRaises(server.ApiError):
            server.file_preview(self.path)
        self.write(b'<!DOCTYPE x [<!ENTITY x "boom">]>' + document('<w:p/>'))
        with self.assertRaises(server.ApiError):
            server.file_preview(self.path)

    def test_excessive_document_xml_is_refused(self):
        self.write(b'x' * (office_preview.XML_MAX + 1))
        with self.assertRaises(server.ApiError):
            server.file_preview(self.path)

    def test_other_office_types_keep_existing_fallback(self):
        path = self.path.with_suffix('.xlsx')
        path.write_bytes(b'example')
        with self.assertRaises(server.ApiError):
            server.file_preview(path)


if __name__ == '__main__':
    unittest.main()
