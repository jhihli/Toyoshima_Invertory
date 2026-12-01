"""Reading a bid screenshot off the request path — the checklist-scan machinery, for bids.

    upload ─► start_processing(): a daemon thread after commit (inline in tests)
       analyzer (production): POST the image to the office image-analyzer, profile 'bid-table',
                task id "bid-scan-<id>-a<attempt>"; its signed callback reaches
                checklist-scans/analyzer-callback/, which hands bid task ids to apply_result()
       ollama (dev): product.bid_reader.read_strips() synchronously in the thread
    result ─► complete(): transcription → draft (product.bids), status 'ready'

Each run writes only if its attempt is still the bid's current one, so a retry always wins.
`manage.py process_checklist_scans` also recovers bids whose callback was lost.
"""
import logging
import re
import threading

import requests
from django.conf import settings
from django.db import close_old_connections, connection, transaction
from django.utils import timezone

from . import bid_reader, bids, scan_analyzer, scan_reader
from .models import Bid

log = logging.getLogger(__name__)
PROFILE = 'bid-table'
_TASK = re.compile(r'^bid-scan-(\d+)-a(\d+)$')


LOG_MAX = 200


def add_log(bid_id, msg, level='info'):
    """Append one line to a bid's processing log (info | ok | warn | error). Row-locked, so the
    background thread, the analyzer callback and the views never overwrite each other."""
    with transaction.atomic():
        b = Bid.objects.select_for_update().filter(pk=bid_id).only('id', 'log').first()
        if b is None:
            return
        entry = {'at': timezone.now().isoformat(), 'level': level, 'msg': str(msg)[:500]}
        b.log = ((b.log or []) + [entry])[-LOG_MAX:]
        b.save(update_fields=['log'])


def log_once(bid, msg, level='info'):
    """add_log unless it is already the latest entry (states noticed while the page polls)."""
    last = bid.log[-1] if bid.log else {}
    if last.get('msg') != msg:
        add_log(bid.id, msg, level)


def task_id(bid):
    return f'bid-scan-{bid.id}-a{bid.attempts}'


def parse_task_id(value):
    m = _TASK.match(value or '')
    return (int(m.group(1)), int(m.group(2))) if m else None


def uses_analyzer():
    return getattr(settings, 'CHECKLIST_SCAN_BACKEND', 'analyzer') == 'analyzer'


def start_processing(bid_id):
    work = submit if uses_analyzer() else read_direct
    if getattr(settings, 'CHECKLIST_SCAN_INLINE', False):
        work(bid_id)
        return
    transaction.on_commit(lambda: threading.Thread(
        target=_run, args=(bid_id, work), daemon=True, name=f'bid-scan-{bid_id}').start())


def _run(bid_id, work):
    close_old_connections()
    try:
        work(bid_id)
    except Exception as e:
        log.exception('bid scan %s crashed', bid_id)
        Bid.objects.filter(pk=bid_id, status='processing').update(
            status='failed', error='Unexpected server error while reading; retry.')
        add_log(bid_id, f'服务器内部错误：{type(e).__name__}: {e}', 'error')
    finally:
        connection.close()


def _finish(bid, attempt, **fields):
    fields['updated_at'] = timezone.now()
    n = Bid.objects.filter(pk=bid.pk, attempts=attempt, status='processing').update(**fields)
    if not n:
        log.info('bid scan %s attempt %s superseded; result dropped', bid.pk, attempt)
    return bool(n)


def fail(bid, attempt, error, **fields):
    ok = _finish(bid, attempt, status='failed', error=error, **fields)
    if ok:
        add_log(bid.id, f'失败：{error}', 'error')
    return ok


def complete(bid, attempt, texts, model):
    transcription = bid_reader.merge_strips(texts)
    n, total = len(transcription['lines']), transcription['total']
    add_log(bid.id, f'识别完成：截图分 {len(texts)} 段读取，读到 {n} 行'
                    + (f'，TOTAL {total:,}' if total is not None else '，没有读到 TOTAL 行'))
    if transcription['conflicts']:
        add_log(bid.id, f'{len(transcription["conflicts"])} 处两段读法不一致，已在对应行标黄，请对照截图', 'warn')
    if not transcription['lines']:
        return fail(bid, attempt, 'No table rows were found in this screenshot. Make sure the table '
                                  '(MPN … Quantity columns) is in the picture, or add the lines by hand.',
                    transcription=transcription, model=model[:64])
    try:
        draft = bids.normalize(bids.from_transcription(transcription))
    except Exception as e:
        log.exception('bid scan %s: draft failed', bid.pk)
        return fail(bid, attempt, f'Read OK, but building the draft failed: {e}',
                    transcription=transcription, model=model[:64])
    ok = _finish(bid, attempt, status='ready', transcription=transcription, draft=draft,
                 model=model[:64], error='')
    if ok:
        matched = sum(1 for l in draft['lines'] if l['part_key'])
        add_log(bid.id, f'已对到库存料号 {matched} / {n} 行，等待审核', 'ok' if matched == n else 'warn')
    return ok


def _image_bytes(bid):
    with bid.image.open('rb') as f:
        return scan_reader.prepare_image(f)


def submit(bid_id):
    bid = Bid.objects.filter(pk=bid_id).first()
    if bid is None or bid.status != 'processing':
        return
    attempt = bid.attempts
    add_log(bid.id, f'第 {attempt} 次读取：发送截图到 office GPU 图像识别服务器…')
    if not (settings.IMAGE_ANALYZER_API_KEY and settings.IMAGE_ANALYZER_CALLBACK_URL):
        fail(bid, attempt, 'The image analyzer is not configured on the server (IMAGE_ANALYZER_* settings).')
        return
    try:
        data, media_type = _image_bytes(bid)
        r = requests.post(f'{scan_analyzer._base()}/batches', headers=scan_analyzer._headers(), timeout=60,
                          data={'task_id': task_id(bid), 'profile': PROFILE,
                                'callback_url': settings.IMAGE_ANALYZER_CALLBACK_URL},
                          files=[('images', (f'bid-{bid.id}.jpg', data, media_type))])
    except scan_reader.ReadError as e:
        fail(bid, attempt, str(e))
        return
    except requests.RequestException as e:
        fail(bid, attempt, f'Could not reach the image analyzer on the office GPU server: {type(e).__name__}. '
                           'Is it on? Retry once it is. (网络或 office 服务器问题)')
        return
    if r.status_code not in (200, 202):
        fail(bid, attempt, f'Image analyzer refused the screenshot ({r.status_code}): {scan_analyzer._detail(r)}')
        return
    add_log(bid.id, 'office 服务器已接收，排队等待识别', 'ok')
    body = r.json()
    if body.get('status') in ('done', 'failed'):
        apply_result(body)


def apply_result(payload):
    """A finished analyzer batch for a bid. Returns True when it belonged to a live attempt."""
    parsed = parse_task_id(payload.get('task_id'))
    if not parsed:
        return False
    bid_id, attempt = parsed
    bid = Bid.objects.filter(pk=bid_id).first()
    if bid is None or bid.status != 'processing' or bid.attempts != attempt:
        return False
    results = payload.get('results') or []
    first = results[0] if results else {}
    if payload.get('status') != 'done' or first.get('status') != 'ok':
        return fail(bid, attempt, 'The image analyzer could not read this screenshot: '
                    + (first.get('error') or payload.get('error') or 'unknown error'))
    usage = first.get('usage') or {}
    add_log(bid.id, f'收到 office 服务器的识别结果（{payload.get("model") or "model"}，'
                    f'{usage.get("output_tokens", 0)} tokens）')
    return complete(bid, attempt, first.get('texts') or {}, f"analyzer:{payload.get('model', '')}")


def read_direct(bid_id):
    """Direct Ollama read (dev / eval)."""
    bid = Bid.objects.filter(pk=bid_id).first()
    if bid is None or bid.status != 'processing':
        return
    attempt = bid.attempts
    base = getattr(settings, 'OLLAMA_URL', 'http://100.125.238.26:11434').rstrip('/')
    model = getattr(settings, 'CHECKLIST_SCAN_OLLAMA_MODEL', 'qwen3-vl:8b-instruct')
    add_log(bid.id, f'第 {attempt} 次读取：直接调用本地模型 {model}…')
    try:
        data, _ = _image_bytes(bid)
        texts, _usage = bid_reader.read_strips(
            data, scan_reader._post_ollama, f'{base}/api/chat', model,
            timeout=getattr(settings, 'CHECKLIST_SCAN_OLLAMA_TIMEOUT', 300),
            num_ctx=getattr(settings, 'CHECKLIST_SCAN_OLLAMA_CTX', 8192))
    except scan_reader.ReadError as e:
        fail(bid, attempt, str(e))
        return
    except requests.RequestException as e:
        fail(bid, attempt, f'Could not reach the local model at {base}: {type(e).__name__}. '
                           'Is the office GPU PC on? (网络或 office 服务器问题)')
        return
    except (RuntimeError, ValueError, OSError) as e:
        fail(bid, attempt, f'Local model error {e}')
        return
    complete(bid, attempt, texts, f'ollama:{model}')


def queue_retry(bid):
    bid.status, bid.error = 'processing', ''
    bid.attempts += 1
    bid.processing_started_at = timezone.now()
    bid.save(update_fields=['status', 'attempts', 'error', 'processing_started_at', 'updated_at'])
    add_log(bid.id, '重新读取截图')
    start_processing(bid.id)


def poll(bid):
    """Ask the agent about a 'processing' bid: 'applied', 'pending', 'missing' or 'error'."""
    try:
        r = requests.get(f'{scan_analyzer._base()}/tasks/{task_id(bid)}', headers=scan_analyzer._headers(),
                         timeout=30)
    except requests.RequestException:
        return 'error'
    if r.status_code == 404:
        return 'missing'
    if r.status_code != 200:
        return 'error'
    body = r.json()
    if body.get('status') in ('done', 'failed'):
        apply_result(body)
        return 'applied'
    return 'pending'
