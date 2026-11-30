"""Scrittore PDF minimo per le sole fixture sintetiche: testo Helvetica e rettangoli.

Evita una dipendenza di scrittura PDF. Output deterministico: stessi input, stessi byte.
Le coordinate hanno origine in alto a sinistra; la y del testo è la linea di base.
"""


class Page:
    def __init__(self, width: float = 595, height: float = 842):
        self.width, self.height = width, height
        self.operations: list[str] = []

    def text(self, x: float, y: float, value: str, size: float = 10):
        # WinAnsi copre l'italiano e il simbolo di grado; altri caratteri sono un errore.
        raw = value.encode("cp1252")
        escaped = "".join(
            f"\\{chr(b)}" if chr(b) in "()\\" else chr(b) if 32 <= b < 127 else f"\\{b:03o}"
            for b in raw
        )
        self.operations.append(
            f"BT /F1 {size:g} Tf {x:.2f} {self.height - y:.2f} Td ({escaped}) Tj ET"
        )

    def rect(self, x0: float, y0: float, x1: float, y1: float, width: float = 0.5):
        self.operations.append(
            f"{width:g} w {x0:.2f} {self.height - y1:.2f} {x1 - x0:.2f} {y1 - y0:.2f} re S"
        )


def build(pages: list[Page]) -> bytes:
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        None,  # Albero delle pagine, noto dopo aver numerato gli oggetti.
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
    ]
    kids = []
    for page in pages:
        stream = "\n".join(page.operations).encode("ascii")
        kids.append(len(objects) + 1)
        objects.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {page.width:g} {page.height:g}] "
            f"/Resources << /Font << /F1 3 0 R >> >> /Contents {len(objects) + 2} 0 R >>".encode()
        )
        objects.append(
            b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream"
        )
    references = " ".join(f"{number} 0 R" for number in kids)
    objects[1] = f"<< /Type /Pages /Kids [{references}] /Count {len(kids)} >>".encode()
    output = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(output))
        output += f"{number} 0 obj\n".encode() + body + b"\nendobj\n"
    start = len(output)
    output += f"xref\n0 {len(objects) + 1}\n".encode() + b"0000000000 65535 f \n"
    output += b"".join(f"{offset:010d} 00000 n \n".encode() for offset in offsets)
    output += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\n".encode()
    output += f"startxref\n{start}\n%%EOF\n".encode()
    return bytes(output)
