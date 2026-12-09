"""Verify the actual portable document structures without external conversion services."""
from io import BytesIO

from docx import Document
from docx.opc.constants import RELATIONSHIP_TYPE

from app.services.document_exports import render


SAMPLE = """## План продвижения

Больше **заявок** на [лендинге](https://example.test/).
`code` и [небезопасная ссылка](file:///private.txt).

- Исследовать аудиторию
- Проверить объявление

| Канал | Бюджет |
| --- | ---: |
| Поиск | 18 000 ₽ |
| Соцсети | 12 000 ₽ |

![Альтернативный текст](https://unreachable.invalid/image.png)
"""


def test_docx_preserves_cyrillic_editable_structure_and_safe_links():
    container = Document(BytesIO(render("Стратегия", SAMPLE, "docx")))
    assert container.paragraphs[0].text == "Стратегия"
    assert container.paragraphs[1].style.name == "Heading 2"
    assert any(p.style.name == "List Bullet" and p.text == "Исследовать аудиторию" for p in container.paragraphs)
    table = container.tables[0]
    assert [cell.text for cell in table.rows[1].cells] == ["Поиск", "18 000 ₽"]
    links = [relation.target_ref for relation in container.part.rels.values()
             if relation.reltype == RELATIONSHIP_TYPE.HYPERLINK]
    assert links == ["https://example.test/"]
    assert sum(len(p.runs) for p in container.paragraphs) > 2
    assert "Альтернативный текст" in [p.text for p in container.paragraphs]
    assert len(container.inline_shapes) == 0


def test_pdf_is_rendered_locally_with_embedded_unicode_font():
    output = render("Стратегия", SAMPLE, "pdf")
    assert output.startswith(b"%PDF-")
    assert b"/FontFile2" in output and b"/ToUnicode" in output
    assert b"https://example.test/" in output
    assert b"/private.txt" not in output and b"unreachable.invalid" not in output
