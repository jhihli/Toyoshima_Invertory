"""Bids (chips sold to a buyer) and the chip stock they draw from. Admin / manager only.

    GET  bids/                       [bid]  (?status=)
    POST bids/                       multipart `image` (screenshot) → read in the background;
                                     or JSON {name?} → an empty bid to fill in by hand
    GET  bids/<pk>/                  bid + draft + check + containers
    PATCH bids/<pk>/                 {name, bid_date, buyer, po_number, note}
    POST bids/<pk>/draft/            {draft} → re-derived + saved (status ready)
    POST bids/<pk>/confirm/          {draft} → reserved (stock taken); 400/409 {error}
    POST bids/<pk>/unreserve/        reserved → ready (stock back)
    POST bids/<pk>/ship/             {shipped_date, buyer?, po_number?} → shipped
    POST bids/<pk>/discard/, retry/
    GET  bids/<pk>/pick-list/        [row] for a reserved / shipped bid
    GET  bids/inventory/             [part]  (?part=<key> → that part's containers)
"""
import os

from django.db import transaction
from django.utils import timezone
from django.utils.dateparse import parse_date
from rest_framework import status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from . import bid_scan, bids, scan_analyzer
from .bid_scan import add_log
from .models import Bid
from .scan_views import _check_image
from .views import IsAdminOrManager

PERMS = [IsAuthenticated, IsAdminOrManager]
META_FIELDS = ('name', 'bid_date', 'buyer', 'po_number', 'note')


def _bad(msg, code=status.HTTP_400_BAD_REQUEST):
    return Response({'error': msg}, status=code)


def _not_found():
    return _bad('Bid not found', status.HTTP_404_NOT_FOUND)


def _image_url(request, bid):
    if not bid.image:
        return None
    public_domain = os.getenv('PUBLIC_DOMAIN', '')
    if public_domain:
        return f'{public_domain}{bid.image.url}'
    return request.build_absolute_uri(bid.image.url)


def _counts(bid):
    if bid.status in ('reserved', 'shipped'):
        ls = list(bid.lines.all())
        return len(ls), sum(l.qty for l in ls)
    ls = (bid.draft or {}).get('lines') or []
    return len(ls), sum(bids._int(l.get('qty')) or 0 for l in ls)


def _summary(request, b, snap=None):
    n, q = _counts(b)
    queue = (scan_analyzer.queue_info(b, snap, bid_scan.task_id(b))
             if snap and b.status == 'processing' else None)
    return {
        'id': b.id, 'name': b.name, 'bid_date': b.bid_date.isoformat() if b.bid_date else None,
        'buyer': b.buyer, 'po_number': b.po_number, 'note': b.note,
        'status': b.status, 'is_stale': b.is_stale, 'image_url': _image_url(request, b),
        'error': b.error, 'attempts': b.attempts, 'model': b.model,
        'created_at': b.created_at.isoformat(), 'updated_at': b.updated_at.isoformat(),
        'processing_started_at': b.processing_started_at.isoformat() if b.processing_started_at else None,
        'reserved_at': b.reserved_at.isoformat() if b.reserved_at else None,
        'shipped_date': b.shipped_date.isoformat() if b.shipped_date else None,
        'line_count': n, 'total_qty': q, 'queue': queue,
        'log': b.log or [],
    }


def _snapshot(items):
    if bid_scan.uses_analyzer() and any(b.status == 'processing' for b in items):
        return scan_analyzer.queue_snapshot()
    return None


def _note_progress(b, queue):
    """States only visible while the page polls (waiting at the office, no result) → the log."""
    if b.status != 'processing':
        return
    if b.is_stale:
        bid_scan.log_once(b, '超过 35 分钟还没有结果：office 服务器可能关机/断网，或结果回传失败。请点 Read again 重试。',
                          'error')
    elif queue and queue.get('status') == 'waiting':
        bid_scan.log_once(b, f'office 服务器暂停排队：{queue.get("wait_reason") or "暂时不可用"}（会自动继续）', 'warn')
    elif queue and (queue.get('position') or 0) > 1:
        bid_scan.log_once(b, f'排队中：前面还有 {queue.get("images_ahead", 0)} 张图')


def _full(request, b, draft=None):
    out = _summary(request, b, _snapshot([b]))
    _note_progress(b, out['queue'])
    if b.status == 'processing':
        b.refresh_from_db(fields=['log'])
        out['log'] = b.log or []
    out['transcription'] = b.transcription
    if b.status == 'ready':
        parts = bids.stock()
        d = bids.normalize(draft if draft is not None else (b.draft or {'lines': []}), parts)
        out['draft'] = d
        out['check'] = bids.check(d, parts)
        out['containers'] = bids.containers_for(d, parts)
        out['parts'] = [{'key': p['key'], 'part': p['part'],
                         'available': sum(c['available'] for c in p['containers'])} for p in parts.values()]
        out['draft_pick_list'] = bids.draft_pick_list(d)
        out['sheet'] = bids.draft_sheet(d, parts)
    else:
        out['draft'] = b.draft
        out['check'] = None
        out['containers'] = {}
        out['parts'] = []
    if b.status in ('reserved', 'shipped'):
        out['pick_list'] = bids.pick_list(b)
        out['snapshot'] = b.snapshot
        # Current status of the earlier bids in the frozen history (for the column headers).
        ids = [h['id'] for h in (b.snapshot or {}).get('history') or []]
        status_now = dict(Bid.objects.filter(pk__in=ids).values_list('id', 'status'))
        out['history_status'] = {str(i): status_now.get(i, 'deleted') for i in ids}
        out['sheet'] = bids.bid_sheet(b)
    return out


def _get(pk, lock=False):
    qs = Bid.objects.all()
    if lock:
        qs = qs.select_for_update()
    return qs.filter(pk=pk).first()


def _who(request):
    u = getattr(request, 'user', None)
    return f'{u.username} ' if u and u.is_authenticated else ''


def _apply_meta(b, data):
    for f in META_FIELDS:
        if f not in data:
            continue
        v = data.get(f)
        if f == 'bid_date':
            if v in (None, ''):
                b.bid_date = None
            else:
                d = parse_date(str(v))
                if d is None:
                    raise bids.BidError('bid_date must be YYYY-MM-DD')
                b.bid_date = d
        else:
            setattr(b, f, str(v or '')[:{'name': 200, 'buyer': 200, 'po_number': 100}.get(f, 5000)])


@api_view(['GET', 'POST'])
@permission_classes(PERMS)
def bid_list_create(request):
    if request.method == 'GET':
        qs = Bid.objects.prefetch_related('lines')
        st = request.query_params.get('status')
        if st:
            qs = qs.filter(status__in=st.split(','))
        else:
            qs = qs.exclude(status='discarded')
        items = list(qs[:300])
        snap = _snapshot(items)
        return Response([_summary(request, b, snap) for b in items])

    today = timezone.localdate()
    b = Bid(name=f'Bid {today.isoformat()}', bid_date=today, created_by=request.user)
    try:
        _apply_meta(b, request.data)
    except bids.BidError as e:
        return _bad(str(e))
    f = request.FILES.get('image')
    if f is not None:
        problem = _check_image(f)
        if problem:
            return _bad(problem)
        b.image, b.status, b.attempts, b.processing_started_at = f, 'processing', 1, timezone.now()
        b.log = [{'at': timezone.now().isoformat(), 'level': 'info',
                  'msg': f'截图已上传（{f.name}，{max(1, f.size // 1024)} KB）'}]
        with transaction.atomic():
            b.save()
            bid_scan.start_processing(b.id)      # after commit (inline in tests)
        b.refresh_from_db()
    else:
        b.status, b.draft = 'ready', {'total': None, 'lines': []}
        b.log = [{'at': timezone.now().isoformat(), 'level': 'info', 'msg': '手动新建（不读截图）'}]
        b.save()
    return Response(_full(request, b), status=status.HTTP_201_CREATED)


@api_view(['GET', 'PATCH'])
@permission_classes(PERMS)
def bid_detail(request, pk):
    b = _get(pk)
    if b is None:
        return _not_found()
    if request.method == 'PATCH':
        try:
            _apply_meta(b, request.data)
        except bids.BidError as e:
            return _bad(str(e))
        b.save(update_fields=[f for f in META_FIELDS if f in request.data] + ['updated_at'])
    return Response(_full(request, b))


@api_view(['POST'])
@permission_classes(PERMS)
def bid_draft(request, pk):
    b = _get(pk)
    if b is None:
        return _not_found()
    if b.status not in ('ready', 'failed'):
        return _bad(f'This bid is {b.get_status_display().lower()}; its lines can no longer be edited.')
    draft = request.data.get('draft')
    if not isinstance(draft, dict):
        return _bad('draft must be an object')
    b.draft = bids.normalize(draft)
    b.status, b.error = 'ready', ''
    b.save(update_fields=['draft', 'status', 'error', 'updated_at'])
    return Response(_full(request, b))


@api_view(['POST'])
@permission_classes(PERMS)
def bid_confirm(request, pk):
    try:
        with transaction.atomic():
            b = _get(pk, lock=True)
            if b is None:
                return _not_found()
            res = bids.confirm(b, request.data.get('draft'))
    except bids.BidError as e:
        return _bad(str(e), e.status)
    add_log(b.id, f'{_who(request)}确认扣库存：{res["lines"]} 行，{res["qty"]:,} 颗，'
                  f'从 {res["containers"]} 盘取货', 'ok')
    b.refresh_from_db()
    return Response(_full(request, b))


@api_view(['POST'])
@permission_classes(PERMS)
def bid_unreserve(request, pk):
    try:
        with transaction.atomic():
            b = _get(pk, lock=True)
            if b is None:
                return _not_found()
            bids.unreserve(b)
    except bids.BidError as e:
        return _bad(str(e), e.status)
    add_log(b.id, f'{_who(request)}取消扣库存，芯片已退回库存', 'warn')
    b.refresh_from_db()
    return Response(_full(request, b))


@api_view(['POST'])
@permission_classes(PERMS)
def bid_ship(request, pk):
    b = _get(pk)
    if b is None:
        return _not_found()
    d = parse_date(str(request.data.get('shipped_date') or ''))
    try:
        bids.ship(b, d, request.data.get('buyer'), request.data.get('po_number'))
    except bids.BidError as e:
        return _bad(str(e), e.status)
    add_log(b.id, f'{_who(request)}标记出货（提货日 {d.isoformat()}）', 'ok')
    b.refresh_from_db()
    return Response(_full(request, b))


@api_view(['POST'])
@permission_classes(PERMS)
def bid_discard(request, pk):
    b = _get(pk)
    if b is None:
        return _not_found()
    if b.status in ('reserved', 'shipped'):
        return _bad('Release the reserved chips first; a shipped bid cannot be discarded.')
    b.status = 'discarded'
    b.save(update_fields=['status', 'updated_at'])
    add_log(b.id, f'{_who(request)}放弃这个 bid', 'warn')
    b.refresh_from_db()
    return Response(_full(request, b))


@api_view(['POST'])
@permission_classes(PERMS)
def bid_retry(request, pk):
    b = _get(pk)
    if b is None:
        return _not_found()
    if not b.image:
        return _bad('This bid has no screenshot to read.')
    if not (b.status in ('failed', 'ready') or b.is_stale):
        return _bad('Only a failed, ready or stuck bid can be read again.')
    bid_scan.queue_retry(b)
    b.refresh_from_db()
    return Response(_full(request, b))


@api_view(['GET'])
@permission_classes(PERMS)
def bid_pick_list(request, pk):
    b = _get(pk)
    if b is None:
        return _not_found()
    return Response(bids.pick_list(b))


@api_view(['GET'])
@permission_classes(PERMS)
def bid_ledger(request):
    """Stock ledger: per part / SO harvested, each reserved or shipped bid's take, available now."""
    return Response(bids.ledger())


@api_view(['GET'])
@permission_classes(PERMS)
def bid_inventory(request):
    parts = bids.stock()
    key = request.query_params.get('part')
    if key:
        p = parts.get(key)
        if p is None:
            return _bad('Part not found', status.HTTP_404_NOT_FOUND)
        return Response({k: v for k, v in p.items()})
    return Response(bids.summary(parts))
