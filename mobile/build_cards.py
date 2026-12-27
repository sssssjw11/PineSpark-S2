"""Make a single, strictly offline HTML file for the demonstration."""
from pathlib import Path
import base64

HERE = Path(__file__).resolve().parent


def render():
    doc = (HERE / "cards-source.html").read_text(encoding="utf-8")
    for name in ("test-receipt.jpg", "sample-timer.png", "sample-event.png"):
        tag = 'src="' + name + '"'
        assert doc.count(tag) == 1, name
        mime = "jpeg" if name.endswith(".jpg") else "png"
        payload = base64.b64encode((HERE / name).read_bytes()).decode("ascii")
        doc = doc.replace(tag, 'src="data:image/' + mime + ';base64,' + payload + '"')
    return doc.encode("utf-8")


def print_pack():
    """Keep original pixels, framing each target on separate A4 landscape paper."""
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.units import mm
    from reportlab.pdfgen.canvas import Canvas

    path = HERE.parent / "output" / "pdf" / "PineDive-samples-A4.pdf"
    path.parent.mkdir(parents=True, exist_ok=True)
    width, height = landscape(A4)
    doc = Canvas(str(path), pagesize=(width, height), pageCompression=1, invariant=1)
    doc.setTitle("PineDive Live | A4 Camera Samples")
    doc.setAuthor("PineDive Live")
    for image in ("test-receipt.jpg", "sample-timer.png", "sample-event.png"):
        h = height - 30 * mm
        w = h * 4 / 3
        doc.drawImage(str(HERE / image), (width - w) / 2, (height - h) / 2,
                      width=w, height=h, preserveAspectRatio=True, anchor="c")
        doc.showPage()
    doc.save()
    print(path.name, path.stat().st_size, "bytes")


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--pdf", action="store_true", help="Include A4 PDF (requires reportlab)")
    options = parser.parse_args()
    output = HERE / "demo.html"
    output.write_bytes(render())
    print(output.name, output.stat().st_size, "bytes")
    if options.pdf:
        print_pack()
