"""Reading lecture files."""
import base64
import io

import pytest
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from app.services.pdf_parser import extract_text_from_pdf_base64

LINES = ["Merge sort splits the list into two halves.", "It merges the two sorted halves.", "Equal items keep their order.",
         "A single item is already sorted.", "Merging takes the smaller front item.", "It needs extra memory for merging.",
         "Its running time does not depend on the input."]


def pdf(*pages, password=None) -> str:
    writer = PdfWriter()
    font = DictionaryObject({NameObject("/Type"): NameObject("/Font"), NameObject("/Subtype"): NameObject("/Type1"),
                             NameObject("/BaseFont"): NameObject("/Helvetica")})
    for lines in pages:
        page = writer.add_blank_page(600, 800)
        page[NameObject("/Resources")] = DictionaryObject({NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})})
        content = DecodedStreamObject()
        text = " ".join(f"({line}) Tj 0 -20 Td" for line in lines)
        content.set_data(f"BT /F1 12 Tf 50 700 Td {text} ET".encode())
        page[NameObject("/Contents")] = writer._add_object(content)
    if password is not None:
        writer.encrypt(user_password=password, owner_password="owner", algorithm="AES-256")
    file = io.BytesIO()
    writer.write(file)
    return base64.b64encode(file.getvalue()).decode()


@pytest.mark.parametrize("password", [None, ""])  # "" is a file that opens freely but may not be changed
def test_the_text_is_read_page_by_page(password):
    result = extract_text_from_pdf_base64(pdf(LINES, LINES[:3], password=password))
    assert result["page_count"] == 2 and not result["is_empty"]
    assert "[Page 1]\n" + LINES[0] in result["raw_text"] and "[Page 2]" in result["raw_text"]


def test_a_scanned_file_is_recognised():
    assert extract_text_from_pdf_base64(pdf([]))["is_empty"]


@pytest.mark.parametrize("file", [
    base64.b64encode(b"this is not a pdf").decode(), base64.b64encode(b"%PDF-1.7\nbroken").decode(), "", pdf(LINES, password="secret")])
def test_a_file_that_cannot_be_read_gives_a_clear_message(file):
    with pytest.raises(RuntimeError, match="could not be read"):
        extract_text_from_pdf_base64(file)
