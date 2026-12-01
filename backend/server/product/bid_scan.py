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
    except Exception:
        log.exception('bid scan %s crashed', bid_id)
        Bid.objects.filter(pk=bid_id, status='processing').update(
            status='failed', error='Unexpected server error while reading; retry.')
    finally:
        connection.close()


def _finish(bid, attempt, **fields):
    fields['updated_at'] = timezone.now()
    n = Bid.objects.filter(pk=bid.pk, attempts=attempt, status='processing').update(**fields)
    if not n:
        log.info('bid scan %s attempt %s superseded; result dropped', bid.pk, attempt)
    return bool(n)


def fail(bid, attempt, error):
    return _finish(bid, attempt, status='failed', error=error)


def complete(bid, attempt, texts, model):
    transcription = bid_reader.merge_strips(texts)
    if not transcription['lines']:
        return _finish(bid, attempt, status='failed', transcription=transcription, model=model[:64],
                       error='No table rows were found in this screenshot. Make sure the table '
                             '(MPN … Quantity columns) is in the picture, or add the lines by hand.')
    try:
        draft = bids.normalize(bids.from_transcription(transcription))
    except Exception as e:
        log.exception('bid scan %s: draft failed', bid.pk)
        return _finish(bid, attempt, status='failed', transcription=transcription, model=model[:64],
                       error=f'Read OK, but building the draft failed: {e}')
    return _finish(bid, attempt, status='ready', transcription=transcription, draft=draft,
                   model=model[:64], error='')


def _image_bytes(bid):
    with bid.image.open('rb') as f:
        return scan_reader.prepare_image(f)


def submit(bid_id):
    bid = Bid.objects.filter(pk=bid_id).first()
    if bid is None or bid.status != 'processing':
        return
    attempt = bid.attempts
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
                           'Is it on? Retry once it is.')
        return
    if r.status_code not in (200, 202):
        fail(bid, attempt, f'Image analyzer refused the screenshot ({r.status_code}): {scan_analyzer._detail(r)}')
        return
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
    return complete(bid, attempt, first.get('texts') or {}, f"analyzer:{payload.get('model', '')}")


def read_direct(bid_id):
    """Direct Ollama read (dev / eval)."""
    bid = Bid.objects.filter(pk=bid_id).first()
    if bid is None or bid.status != 'processing':
        return
    attempt = bid.attempts
    base = getattr(settings, 'OLLAMA_URL', 'http://100.125.238.26:11434').rstrip('/')
    model = getattr(settings, 'CHECKLIST_SCAN_OLLAMA_MODEL', 'qwen3-vl:8b-instruct')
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
        fail(bid, attempt, f'Could not reach the local model at {base} (is the office GPU PC on?): {e}')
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
