"""Generate a compact PDF with CODE, OUTPUT, and IMAGES sections."""

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import cm
from reportlab.lib.utils import ImageReader
from reportlab.platypus import Image as RLImage
from reportlab.platypus import PageBreak, Paragraph, Preformatted, SimpleDocTemplate, Spacer, Table, TableStyle

PAGE_W, _PAGE_H = A4


def _build_styles():
    styles = {}
    styles["section"] = ParagraphStyle(
        "section",
        fontName="Helvetica-Bold",
        fontSize=12,
        leading=14,
        textColor=colors.HexColor("#111827"),
        spaceAfter=4,
    )
    styles["code"] = ParagraphStyle(
        "code",
        fontName="Courier",
        fontSize=8.5,
        leading=10.5,
        textColor=colors.HexColor("#111827"),
    )
    styles["stdout"] = ParagraphStyle(
        "stdout",
        fontName="Courier",
        fontSize=8.5,
        leading=10.5,
        textColor=colors.HexColor("#111111"),
    )
    return styles


def _flow_text(text: str, max_cols: int = 130) -> str:
    lines = (text or "").splitlines()
    if not lines:
        return ""

    wrapped = []
    for line in lines:
        line = line.replace("\t", "    ")
        if len(line) <= max_cols:
            wrapped.append(line)
            continue
        start = 0
        while start < len(line):
            wrapped.append(line[start : start + max_cols])
            start += max_cols
    return "\n".join(wrapped)


def _text_blocks(text: str, style, bg_color: str, chunk_lines: int = 24):
    # Compatibility alias in case older helper code paths reference source_code.
    source_code = text
    lines = text.splitlines() if text else []
    if not lines:
        lines = ["(empty file)"]

    blocks = []
    for start in range(0, len(lines), chunk_lines):
        block = lines[start : start + chunk_lines]
        body = "\n".join(block)

        table = Table(
            [[Preformatted(body, style)]],
            colWidths=[PAGE_W - 1.4 * cm],
        )
        table.setStyle(
            TableStyle(
                [
                    ("BOX", (0, 0), (-1, -1), 0.6, colors.HexColor("#d1d5db")),
                    ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor(bg_color)),
                    ("LEFTPADDING", (0, 0), (-1, -1), 4),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 4),
                    ("TOPPADDING", (0, 0), (-1, -1), 4),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                ]
            )
        )
        blocks.append(table)

    return blocks


def _image_flowables(image_paths: list[str], max_width: float, max_height: float):
    items = []
    for img_path in image_paths or []:
        try:
            reader = ImageReader(img_path)
            w, h = reader.getSize()
            if not w or not h:
                continue
            scale = min(max_width / float(w), max_height / float(h), 1.0)
            item = RLImage(img_path, width=float(w) * scale, height=float(h) * scale)
            items.append(item)
            items.append(Spacer(1, 0.2 * cm))
        except Exception:
            continue
    return items


def generate_pdf(
    filename: str,
    source_code: str,
    stdout: str,
    stderr: str,
    images: list,
    output_path: str,
) -> str:
    """Generate compact PDF with CODE, OUTPUT, and IMAGES sections."""

    doc = SimpleDocTemplate(
        output_path,
        pagesize=A4,
        leftMargin=0.45 * cm,
        rightMargin=0.45 * cm,
        topMargin=0.45 * cm,
        bottomMargin=0.45 * cm,
        title=f"PyRunner - {filename}",
        author="PyRunner",
    )

    styles = _build_styles()
    story = []

    source_text = _flow_text(source_code or "(empty file)")
    output_text = []
    out_body = (stdout or "").strip()
    err_body = (stderr or "").strip()
    output_text.append("STDOUT:")
    output_text.append(out_body if out_body else "(no output)")
    if err_body:
        output_text.append("")
        output_text.append("STDERR:")
        output_text.append(err_body)
    output_combined = _flow_text("\n".join(output_text))

    story.append(Paragraph("CODE:", styles["section"]))
    for table in _text_blocks(source_text, styles["code"], "#f9fafb", chunk_lines=24):
        story.append(table)
        story.append(Spacer(1, 0.04 * cm))

    story.append(PageBreak())
    story.append(Paragraph("OUTPUT:", styles["section"]))
    for table in _text_blocks(output_combined, styles["stdout"], "#f8fafc", chunk_lines=24):
        story.append(table)
        story.append(Spacer(1, 0.04 * cm))

    story.append(PageBreak())
    story.append(Paragraph("IMAGES:", styles["section"]))
    image_items = _image_flowables(images or [], doc.width, 10.5 * cm)
    if image_items:
        story.extend(image_items)
    else:
        story.append(Paragraph("(no images)", styles["stdout"]))

    doc.build(story)
    return output_path
