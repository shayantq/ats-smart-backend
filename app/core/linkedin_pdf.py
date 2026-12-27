"""فرایند مستقل خواندن PDF. فقط ورودی و خروجی استاندارد، بدون فایل یا نشانی کاربر."""

import json
import sys


def extract(data):
    import fitz
    from pymupdf.utils import get_links, get_text

    fitz.TOOLS.mupdf_display_errors(False)
    fitz.TOOLS.mupdf_display_warnings(False)
    lines = []
    sidebar_lines = []
    size = 0
    with fitz.open(filetype="pdf", stream=data) as doc:
        if (
            not doc.is_pdf
            or doc.is_repaired
            or doc.needs_pass
            or doc.is_encrypted
            or not 1 <= doc.page_count <= 20
            or doc.xref_length() > 20000
            or doc.embfile_count()
        ):
            raise ValueError()
        for ref in range(1, doc.xref_length()):
            obj = doc.xref_object(ref, compressed=True)
            if any(
                key in obj
                for key in ("/JavaScript", "/JS ", "/Launch", "/EmbeddedFile", "/RichMedia", "/XFA", "/OpenAction")
            ):
                raise ValueError()
        for n in range(doc.page_count):
            page = doc.load_page(n)
            if max(page.rect.width, page.rect.height) > 3000:
                raise ValueError()
            rows = []
            flags = fitz.TEXTFLAGS_DICT & ~fitz.TEXT_PRESERVE_IMAGES
            layout = get_text(page, "dict", flags=flags)
            if not isinstance(layout, dict):
                raise ValueError()
            for block in layout["blocks"]:
                for line in block.get("lines", []):
                    spans = line["spans"]
                    value = "".join(span["text"] for span in spans).strip()
                    if not value:
                        continue
                    size += len(value)
                    if size > 120000 or len(rows) >= 500 or len(value) > 2000:
                        raise ValueError()
                    x, y, _, _ = line["bbox"]
                    rows.append((x / page.rect.width, y, max(span["size"] for span in spans), value))
            labels = ("contact", "top skills", "تماس", "مهارت‌ها")
            sidebar = any(x < 0.33 and s.lower() in labels for x, y, f, s in rows)
            # ادامهٔ سابقهٔ کاری در صفحهٔ بعد نباید زیر عنوان مهارت‌های ستون کناری قرار بگیرد.
            for x, y, font, value in sorted(rows, key=lambda row: (row[1], row[0])):
                target = sidebar_lines if sidebar and x < 0.33 else lines
                target.append([n + 1, round(font, 1), value])
            for link in get_links(page):
                uri = link.get("uri", "")
                if uri and "linkedin.com/in/" in uri.lower() and len(uri) < 2048:
                    lines.append([n + 1, 0, uri])
                    size += len(uri)
                    if size > 120000:
                        raise ValueError()
        return dict(pages=doc.page_count, lines=lines + sidebar_lines)


if __name__ == "__main__":
    if sys.platform == "linux":
        import resource

        resource.setrlimit(resource.RLIMIT_CPU, (12, 14))
        resource.setrlimit(resource.RLIMIT_AS, (768 * 1024**2,) * 2)
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    try:
        sys.stdout.buffer.write(json.dumps(extract(sys.stdin.buffer.read()), ensure_ascii=False).encode())
    except Exception:
        sys.exit(2)
