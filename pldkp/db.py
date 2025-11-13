from typing import Any, Dict, List, Optional, Tuple
from pathlib import Path
import time
import json
import os

import config as cfg

try:
    import openpyxl
except Exception:
    openpyxl = None

HEADERS = ['date','type','symbol','entry','targets','stop','leverage','source','channel_id','message_id','raw_text','has_media','contains_link','sender_id','spam_flag','spam_reason','spam_score','lang']

def _excel_path():
    Path(cfg.SAVE_FOLDER).mkdir(parents=True, exist_ok=True)
    p = Path(cfg.EXCEL_PATH)
    p.parent.mkdir(parents=True, exist_ok=True)
    return p

def _load_all() -> List[Dict[str, Any]]:
    p = _excel_path()
    rows: List[Dict[str, Any]] = []
    if p.exists() and openpyxl:
        wb = openpyxl.load_workbook(str(p))
        ws = wb.active
        hdr = [c.value for c in ws[1]]
        for r in ws.iter_rows(min_row=2, values_only=True):
            d = {}
            for i, k in enumerate(hdr):
                d[k] = r[i] if i < len(r) else None
            rows.append(d)
        return rows
    csvp = p.with_suffix('.csv') if p.suffix.lower() != '.csv' else p
    if csvp.exists():
        with open(csvp, 'r', encoding='utf-8') as f:
            import csv
            rd = csv.DictReader(f)
            for d in rd:
                rows.append(d)
    return rows

def _save_all(rows: List[Dict[str, Any]]):
    p = _excel_path()
    if openpyxl:
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.append(HEADERS)
        for r in rows:
            ws.append([r.get(h) for h in HEADERS])
        wb.save(str(p))
        return
    csvp = p.with_suffix('.csv') if p.suffix.lower() != '.csv' else p
    with open(csvp, 'w', encoding='utf-8', newline='') as f:
        import csv
        wr = csv.DictWriter(f, fieldnames=HEADERS)
        wr.writeheader()
        for r in rows:
            wr.writerow({h: r.get(h) for h in HEADERS})

def ensure_indexes():
    return True

def upsert_signals(items: List[Dict[str, Any]]) -> Tuple[int, int]:
    rows = _load_all()
    key_to_idx = {}
    for i, r in enumerate(rows):
        key_to_idx[(str(r.get('channel_id')), str(r.get('message_id')))] = i
    ins = upd = 0
    for it in items:
        k = (str(it.get('channel_id')), str(it.get('message_id')))
        rec = {h: it.get(h) for h in HEADERS}
        if k in key_to_idx:
            rows[key_to_idx[k]] = rec
            upd += 1
        else:
            rows.append(rec)
            key_to_idx[k] = len(rows)-1
            ins += 1
    _save_all(rows)
    return ins, upd

SPAM_HEADERS = ['date','channel_id','message_id','sender_id','source','reason','text']

def _spam_path():
    Path(cfg.SAVE_FOLDER).mkdir(parents=True, exist_ok=True)
    p = Path(cfg.SPAM_LOG_PATH)
    p.parent.mkdir(parents=True, exist_ok=True)
    return p

def _spam_load_all() -> List[Dict[str, Any]]:
    p = _spam_path()
    rows: List[Dict[str, Any]] = []
    if p.exists() and openpyxl:
        wb = openpyxl.load_workbook(str(p))
        ws = wb.active
        hdr = [c.value for c in ws[1]]
        for r in ws.iter_rows(min_row=2, values_only=True):
            d = {}
            for i, k in enumerate(hdr):
                d[k] = r[i] if i < len(r) else None
            rows.append(d)
        return rows
    csvp = p.with_suffix('.csv') if p.suffix.lower() != '.csv' else p
    if csvp.exists():
        with open(csvp, 'r', encoding='utf-8') as f:
            import csv
            rd = csv.DictReader(f)
            for d in rd:
                rows.append(d)
    return rows

def _spam_save_all(rows: List[Dict[str, Any]]):
    p = _spam_path()
    if openpyxl:
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.append(SPAM_HEADERS)
        for r in rows:
            ws.append([r.get(h) for h in SPAM_HEADERS])
        wb.save(str(p))
        return
    csvp = p.with_suffix('.csv') if p.suffix.lower() != '.csv' else p
    with open(csvp, 'w', encoding='utf-8', newline='') as f:
        import csv
        wr = csv.DictWriter(f, fieldnames=SPAM_HEADERS)
        wr.writeheader()
        for r in rows:
            wr.writerow({h: r.get(h) for h in SPAM_HEADERS})

def log_spam(items: List[Dict[str, Any]]):
    rows = _spam_load_all()
    key_to_idx = {}
    for i, r in enumerate(rows):
        key_to_idx[(str(r.get('channel_id')), str(r.get('message_id')))] = i
    for it in items:
        k = (str(it.get('channel_id')), str(it.get('message_id')))
        rec = {h: it.get(h) for h in SPAM_HEADERS}
        if k in key_to_idx:
            rows[key_to_idx[k]] = rec
        else:
            rows.append(rec)
            key_to_idx[k] = len(rows)-1
    _spam_save_all(rows)

def spam_stats():
    rows = _spam_load_all()
    total = len(rows)
    by_reason: Dict[str, int] = {}
    senders: Dict[str, int] = {}
    for r in rows:
        rs = str(r.get('reason') or 'unknown')
        by_reason[rs] = by_reason.get(rs, 0) + 1
        sd = str(r.get('sender_id') or 'unknown')
        senders[sd] = senders.get(sd, 0) + 1
    top_senders = dict(sorted(senders.items(), key=lambda x: x[1], reverse=True))
    return {'total': total, 'by_reason': by_reason, 'top_senders': top_senders}

def query_signals(filters: Dict[str, Any], page: int, page_size: int, sort: List[Tuple[str, int]]):
    rows = _load_all()
    def match(r):
        if filters.get('q'):
            q = filters['q'].lower()
            hay = (r.get('raw_text') or '') + ' ' + (r.get('symbol') or '')
            if q not in hay.lower():
                return False
        for k in ('type','symbol','source'):
            v = filters.get(k)
            if v and str(r.get(k) or '') != str(v):
                return False
        df = filters.get('date_from')
        dt = filters.get('date_to')
        if df or dt:
            d = str(r.get('date') or '')
            if df and d < df:
                return False
            if dt and d > dt:
                return False
        return True
    rows = [r for r in rows if match(r)]
    if sort:
        key, direction = sort[0]
        rev = direction < 0
        rows.sort(key=lambda r: str(r.get(key) or ''), reverse=rev)
    total = len(rows)
    start = max(0, (page-1)*page_size)
    items = rows[start:start+page_size]
    return {'total': total, 'items': items}

def stats_summary():
    rows = _load_all()
    by_type = {}
    by_symbol = {}
    for r in rows:
        t = (r.get('type') or 'unknown')
        s = (r.get('symbol') or 'unknown')
        by_type[t] = by_type.get(t, 0) + 1
        by_symbol[s] = by_symbol.get(s, 0) + 1
    return {'by_type': by_type, 'by_symbol': by_symbol}

def export_csv(filters: Dict[str, Any]) -> str:
    qres = query_signals(filters, page=1, page_size=1000000, sort=[('date', -1)])
    rows = qres['items']
    headers = HEADERS
    out = [','.join(headers)]
    def esc(x):
        s = '' if x is None else str(x)
        s = s.replace('"', '""')
        return f'"{s}"'
    for r in rows:
        out.append(','.join([esc(r.get(h)) for h in headers]))
    return '\n'.join(out)

def backup_dump():
    rows = _load_all()
    Path(cfg.BACKUP_DIR).mkdir(parents=True, exist_ok=True)
    ts = time.strftime('%Y%m%d_%H%M%S')
    path = Path(cfg.BACKUP_DIR) / f'signals_{ts}.json'
    with open(path, 'w', encoding='utf-8') as f:
        json.dump(rows, f, ensure_ascii=False, indent=2, default=str)
    return str(path)

def _parse_prices(s: Any) -> List[float]:
    t = '' if s is None else str(s)
    t = t.replace('|', ' ').replace('/', ' ').replace(',', ' ').replace('\n', ' ')
    out = []
    for p in t.split():
        try:
            out.append(float(p))
        except Exception:
            pass
    return out

def compute_avg_roi(entry: Any, targets: Any, sig_type: Any) -> Optional[float]:
    ep = _parse_prices(entry)
    tp = _parse_prices(targets)
    if not ep or not tp:
        return None
    e = ep[0]
    diffs = []
    for t in tp:
        try:
            if str(sig_type).upper() == 'SHORT':
                diffs.append((e - t) / e * 100.0)
            else:
                diffs.append((t - e) / e * 100.0)
        except Exception:
            pass
    if not diffs:
        return None
    return sum(diffs) / len(diffs)

def compute_symbol_stats():
    rows = _load_all()
    stats = {}
    for r in rows:
        key = ((r.get('symbol') or '').upper(), (str(r.get('type') or '').upper()))
        s = stats.get(key, {'total': 0, 'with_targets': 0, 'with_stop': 0})
        s['total'] += 1
        if str(r.get('targets') or '').strip():
            s['with_targets'] += 1
        if str(r.get('stop') or '').strip():
            s['with_stop'] += 1
        stats[key] = s
    return stats

def enrich_signals_for_cards(items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    stats = compute_symbol_stats()
    now = time.strftime('%Y-%m-%d %H:%M:%S')
    out = []
    for r in items:
        sym = (r.get('symbol') or '').upper()
        typ = (str(r.get('type') or '')).upper()
        st = stats.get((sym, typ), {'total': 0, 'with_targets': 0, 'with_stop': 0})
        base = 50.0
        try:
            base += 25.0 * (st['with_targets'] / st['total']) if st['total'] else 0.0
            base += 25.0 * (st['with_stop'] / st['total']) if st['total'] else 0.0
        except Exception:
            pass
        if r.get('has_media'): base += 8.0
        if r.get('contains_link'): base += 4.0
        prob = max(0.0, min(100.0, base))
        avg_roi = compute_avg_roi(r.get('entry'), r.get('targets'), typ)
        lev = r.get('leverage') or 0
        hold = 1 if isinstance(lev, int) and lev >= 10 else 3
        hist_success = None
        try:
            hist_success = int(100.0 * (st['with_targets'] / st['total'])) if st['total'] else None
        except Exception:
            hist_success = None
        cur_price = None
        ep = _parse_prices(r.get('entry'))
        if ep:
            try:
                cur_price = float(ep[0])
            except Exception:
                cur_price = None
        r2 = dict(r)
        r2['probability'] = prob
        r2['avg_roi'] = avg_roi
        r2['holding_days'] = hold
        r2['historical_success'] = hist_success
        r2['updated_at'] = now
        r2['current_price'] = cur_price
        out.append(r2)
    return out
