"""Extract text from the Word stories used by uploaded response examples."""
from io import BytesIO
from zipfile import ZipFile

from docx import Document
from docx.oxml.ns import qn
from lxml import etree

MAX_DOCUMENT_BYTES = 10 * 1024 * 1024
DOCX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"

PARAGRAPH = qn("w:p")
TEXT = qn("w:t")
SEPARATORS = {qn("w:tab"): "\t", qn("w:br"): "\n", qn("w:cr"): "\n"}
STORY_TYPES = {"header", "footer", "footnotes", "endnotes"}


def read_template(content: bytes) -> tuple[str, str]:
    stream = BytesIO(content)
    with ZipFile(stream) as archive:
        if sum(part.file_size for part in archive.infolist()) > 10 * MAX_DOCUMENT_BYTES:
            raise ValueError("Word-документ слишком велик после распаковки")
    stream.seek(0)
    document = Document(stream)
    title = ""
    for style_name in ("Title", "Heading 1"):
        title = next((p.text.strip() for p in document.paragraphs
                      if p.style.name == style_name and p.text.strip()), "")
        if title:
            break
    title = title or document.core_properties.title.strip()
    stories = [document.element.body]
    parser = etree.XMLParser(resolve_entities=False, no_network=True)
    for part in document.part.related_parts.values():
        story_type = part.content_type.rsplit(".", 1)[-1].removesuffix("+xml")
        if story_type in STORY_TYPES:
            stories.append(etree.fromstring(part.blob, parser))

    paragraphs = []
    for story in stories:
        for paragraph in story.iter(PARAGRAPH):
            pieces = []
            for element in paragraph.iterdescendants(TEXT, *SEPARATORS):
                # Text boxes contain their own paragraphs. Read them once, separately.
                if next(element.iterancestors(PARAGRAPH), None) is paragraph:
                    pieces.append((element.text or "") if element.tag == TEXT else SEPARATORS[element.tag])
            paragraphs.append("".join(pieces))
    return title, "\n".join(paragraphs).strip()
