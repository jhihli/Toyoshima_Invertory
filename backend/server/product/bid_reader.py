"""Reading a screenshot of the buyer's bid table (Paul's "chips sold in the <month> bid" e-mail).

The table is PRINTED text in an e-mail, so it reads far more easily than a handwritten 清單 —
but the screenshot has no fixed layout (the table sits wherever the e-mail put it), and an 8B
vision model drops rows when asked for a long table in one go. So the image is cut into
horizontal strips that overlap by a quarter strip (every row lies whole inside at least one
strip), each strip is enlarged and read on its own, and the strips' lines are merged here on
the table's Line Number.

The same crops and prompt live in the office image-analyzer agent (profile `bid-table`,
src/analyzer/profiles.py) — change both together.

Two checks catch a misread: the line quantities must add up to the TOTAL row, and line
numbers should run without gaps. Both are surfaced in the draft, never silently fixed.
"""
import base64
import io
import re

STRIP_HEIGHT = 0.30      # strip height as a fraction of the image WIDTH (tables are wide)
STRIP_OVERLAP = 0.25     # fraction of a strip shared with the next one
UPSCALE_WIDTH = 1400

PROMPT = (
    "This is part of a screenshot of an e-mail. It may show part of a PRINTED table of chips with columns "
    "MPN, Standard Description, Manufacturer, Pickup Location, Item Group, Line Number, Quantity. "
    "For every table row that is COMPLETELY visible (skip the header row and any row cut off at the top or "
    "bottom edge), output one line:\n"
    "LINE NUMBER | MPN | QUANTITY | MANUFACTURER | ITEM GROUP\n"
    "Copy the MPN exactly, character by character. Leave a field empty when the cell is empty. "
    "If the TOTAL row is visible, also output: TOTAL | <total quantity>\n"
    "Output only these lines. If no table rows are visible, output NONE."
)


def strip_boxes(w, h):
    """(top, bottom) pixel rows of each strip, covering the whole image."""
    sh = max(1, int(w * STRIP_HEIGHT))
    if h <= sh:
        return [(0, h)]
    step = max(1, int(sh * (1 - STRIP_OVERLAP)))
    boxes, top = [], 0
    while True:
        bottom = top + sh
        if bottom >= h:
            boxes.append((max(0, h - sh), h))
            break
        boxes.append((top, bottom))
        top += step
    return boxes


def crop_strips(image_bytes):
    """[(name, jpeg_bytes)] — one per strip, enlarged to UPSCALE_WIDTH when narrower."""
    from PIL import Image
    im = Image.open(io.BytesIO(image_bytes)).convert('RGB')
    w, h = im.size
    out = []
    for i, (t, b) in enumerate(strip_boxes(w, h), 1):
        c = im.crop((0, t, w, b))
        if c.width < UPSCALE_WIDTH:
            c = c.resize((UPSCALE_WIDTH, int(c.height * UPSCALE_WIDTH / c.width)), Image.LANCZOS)
        buf = io.BytesIO()
        c.save(buf, 'JPEG', quality=92)
        out.append((f'strip{i}', buf.getvalue()))
    return out


def _int(s):
    s = re.sub(r'[,\s]', '', s or '')
    return int(s) if s.isdigit() else None


def parse_strip(text):
    """One strip's reply → (rows, total). Rows are dicts; malformed lines are skipped."""
    rows, total = [], None
    for raw in (text or '').splitlines():
        line = raw.strip().strip('`').strip()
        if not line or line.upper() == 'NONE' or '|' not in line:
            continue
        cells = [c.strip() for c in line.split('|')]
        if cells and cells[0] == '':
            cells = cells[1:]                       # "| 200 | ..." markdown style
        if cells and cells[0].upper().startswith('TOTAL'):
            nums = [_int(c) for c in cells[1:] if _int(c) is not None]
            if nums:
                total = nums[-1]
            continue
        cells += [''] * (6 - len(cells))
        line_no, mpn, qty = _int(cells[0]), cells[1], _int(cells[2])
        if line_no is None and _int(cells[1]) is not None and _int(cells[0]) is None:
            continue                                # header-ish line
        if not mpn or qty is None:
            continue
        if mpn.upper() in ('MPN', 'ITEM NUMBER'):
            continue
        rows.append({'line_number': line_no, 'mpn': ' '.join(mpn.split()), 'qty': qty,
                     'manufacturer': cells[3], 'item_group': cells[4],
                     'description': ' | '.join(c for c in cells[5:] if c)})
    return rows, total


def merge_strips(texts):
    """{strip name: reply} → transcription {lines, total, conflicts}.

    A row seen in two strips is merged on its Line Number (or MPN when it has none). When
    two readings disagree, the first is kept and the disagreement is recorded — the review
    screen shows it."""
    lines, by_key, totals, conflicts = [], {}, [], []
    for name in sorted(texts, key=lambda n: int(re.sub(r'\D', '', n) or 0)):
        rows, total = parse_strip(texts[name])
        if total is not None:
            totals.append(total)
        for r in rows:
            key = ('n', r['line_number']) if r['line_number'] is not None else ('m', r['mpn'].upper())
            seen = by_key.get(key)
            if seen is None:
                by_key[key] = r
                lines.append(r)
                continue
            for f in ('mpn', 'qty'):
                if str(seen[f]).upper() != str(r[f]).upper():
                    conflicts.append({'line_number': r['line_number'], 'field': f,
                                      'values': [seen[f], r[f]]})
            for f in ('manufacturer', 'item_group', 'description'):
                if not seen[f] and r[f]:
                    seen[f] = r[f]
    lines.sort(key=lambda r: (r['line_number'] is None, r['line_number'] or 0))
    total = max(set(totals), key=totals.count) if totals else None
    return {'lines': lines, 'total': total, 'conflicts': conflicts}


def read_strips(image_bytes, post, url, model, timeout, num_ctx=8192):
    """Ask the model about each strip (direct Ollama backend). Returns ({strip: text}, usage)."""
    texts, usage = {}, {'input_tokens': 0, 'output_tokens': 0, 'cache_read_tokens': 0, 'cache_write_tokens': 0}
    for name, data in crop_strips(image_bytes):
        payload = {
            'model': model, 'stream': False, 'keep_alive': '30m',
            'options': {'temperature': 0, 'num_ctx': num_ctx, 'num_predict': 800},
            'messages': [{'role': 'user', 'content': PROMPT,
                          'images': [base64.standard_b64encode(data).decode('ascii')]}],
        }
        resp = post(url, payload, timeout)
        if resp.status_code != 200:
            raise RuntimeError(f'{resp.status_code}: {resp.text[:300]}')
        body = resp.json()
        texts[name] = (body.get('message') or {}).get('content', '')
        usage['input_tokens'] += body.get('prompt_eval_count', 0) or 0
        usage['output_tokens'] += body.get('eval_count', 0) or 0
    return texts, usage
