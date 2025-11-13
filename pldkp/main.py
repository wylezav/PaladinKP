import asyncio
import json
from pathlib import Path
from typing import Optional, Sequence, Any, Dict, List
import re
import time

from telethon import TelegramClient
from telethon.errors import SessionPasswordNeededError, PhoneNumberUnoccupiedError

import config as cfg
from finder import get_targets, find_folder_id
from db import ensure_indexes, upsert_signals, log_spam


async def parse_channels(client: TelegramClient,
                         channels: Optional[Sequence[Any]] = None,
                         folder_id: Optional[int] = None,
                         folder_name: Optional[str] = None,
                         messages_limit: Optional[int] = None,
                         save_folder: Optional[str] = None,
                         channel_filters: Optional[Dict[Any, Dict[str, Any]]] = None,
                         spam_filters: Optional[Dict[str, Any]] = None):
    """
    Парсер сообщений. Параметры можно переопределить — тогда не будут использоваться значения из config.
    """
    messages_limit = int(messages_limit) if messages_limit is not None else cfg.MESSAGES_LIMIT
    save_folder = save_folder or cfg.SAVE_FOLDER
    channels = list(channels) if channels is not None else cfg.CHANNELS
    folder_id = folder_id if folder_id is not None else cfg.FOLDER_ID
    folder_name = folder_name if folder_name is not None else cfg.FOLDER_NAME

    Path(save_folder).mkdir(parents=True, exist_ok=True)
    channel_filters = channel_filters or {}
    spam_filters = spam_filters or {}
    sf_enable = bool(spam_filters.get('enable_spam_filter'))
    sf_block = bool(spam_filters.get('block_spam', True))
    sf_highlight = bool(spam_filters.get('highlight_spam', True))
    sf_keywords = [str(x).strip() for x in (spam_filters.get('spam_keywords') or []) if str(x).strip()]
    sf_regex = [str(x).strip() for x in (spam_filters.get('spam_regex') or []) if str(x).strip()]
    sf_max_per_min = int(spam_filters.get('max_msgs_per_minute') or 20)
    sf_ban_minutes = int(spam_filters.get('ban_minutes') or 60)
    rx_list = []
    for r in sf_regex:
        try:
            rx_list.append(re.compile(r, re.I))
        except Exception:
            pass
    freq_map: Dict[str, List[float]] = {}
    banned: Dict[str, float] = {}

    targets = await get_targets(client, channels, folder_id, folder_name)
    if not targets:
        print('No channels to parse (targets list is empty).')
        return
    ensure_indexes()

    for ent in targets:
        msgs = []
        async for m in client.iter_messages(ent, limit=messages_limit):
            eid = getattr(ent, 'id', None)
            f = channel_filters.get(eid) or channel_filters.get(str(eid)) or {}
            t = m.message or ''
            has_media = bool(m.media)
            contains_link = False
            try:
                if m.entities:
                    for e in (m.entities or []):
                        if getattr(e, 'url', None) or e.__class__.__name__.lower().find('url') != -1:
                            contains_link = True
                            break
                if not contains_link and t:
                    if ('http://' in t) or ('https://' in t) or ('t.me/' in t):
                        contains_link = True
            except Exception:
                pass

            if f.get('has_media') is True and not has_media:
                continue
            if f.get('contains_link') is True and not contains_link:
                continue
            tc = f.get('text_contains')
            if isinstance(tc, str) and tc.strip():
                patt = tc.strip()
                ok = False
                try:
                    if re.search(patt, t or ''):
                        ok = True
                except Exception:
                    if (t or '').lower().find(patt.lower()) != -1:
                        ok = True
                if not ok:
                    continue

            sender_id = getattr(m, 'sender_id', None)
            norm = normalize_signal(t)
            tpl = f.get('parsing_templates') if isinstance(f, dict) else None
            if isinstance(tpl, dict) and tpl:
                try:
                    ext = apply_channel_templates(t, tpl)
                    if ext:
                        for k, v in ext.items():
                            norm[k] = v
                except Exception:
                    pass
            spam_flag = False
            spam_reason = None
            spam_score = 0
            lang = None
            if sf_enable:
                now = time.time()
                sid = str(sender_id or '')
                lst = freq_map.get(sid) or []
                lst = [x for x in lst if now - x < 60.0]
                lst.append(now)
                freq_map[sid] = lst
                if sid in banned and banned[sid] > now:
                    spam_flag = True
                    spam_reason = 'banned'
                elif len(lst) > sf_max_per_min:
                    spam_flag = True
                    spam_reason = 'frequency'
                    banned[sid] = now + 60.0 * sf_ban_minutes
                if not spam_flag:
                    low = (t or '').lower()
                    for kw in sf_keywords:
                        if kw and kw.lower() in low:
                            spam_score += 2
                            spam_reason = 'keywords'
                            break
                    if not spam_reason:
                        for rx in rx_list:
                            try:
                                if rx.search(t or ''):
                                    spam_score += 2
                                    spam_reason = 'regex'
                                    break
                            except Exception:
                                pass
                    if contains_link:
                        spam_score += 1
                    if spam_score >= 2:
                        spam_flag = True
                        if not spam_reason:
                            spam_reason = 'score'
                try:
                    s = t or ''
                    if re.search(r'[\u0400-\u04FF]', s):
                        lang = 'ru'
                    elif re.search(r'[A-Za-z]', s):
                        lang = 'en'
                except Exception:
                    lang = None
            msgs.append({
                'id': m.id,
                'date': m.date.isoformat() if m.date else None,
                'text': t,
                'has_media': has_media,
                'contains_link': contains_link,
                'normalized': norm,
                'sender_id': sender_id,
                'spam_flag': spam_flag if sf_highlight else False,
                'spam_reason': spam_reason,
                'spam_score': spam_score,
                'lang': lang
            })
            if sf_enable and spam_flag and sf_block:
                try:
                    log_spam([{
                        'date': m.date.isoformat() if m.date else None,
                        'channel_id': getattr(ent, 'id', None),
                        'message_id': m.id,
                        'sender_id': sender_id,
                        'source': getattr(ent, 'title', getattr(ent, 'username', str(getattr(ent, 'id', 'unknown')))),
                        'reason': spam_reason,
                        'text': t
                    }])
                except Exception:
                    pass
                continue
        title = getattr(ent, 'title', getattr(ent, 'username', str(getattr(ent, 'id', 'unknown'))))
        safe_name = (getattr(ent, 'username', None) or str(getattr(ent, 'id', 'unknown'))).strip('@')
        fname = Path(save_folder) / f"{safe_name}_{ent.id}.json"
        with open(fname, 'w', encoding='utf-8') as f:
            import json
            json.dump(msgs, f, ensure_ascii=False, indent=2)
        print(f'Saved {len(msgs)} messages from "{title}" -> {fname}')

        # save to MongoDB
        docs = []
        for j in msgs:
            n = j.get('normalized') or {}
            docs.append({
                'channel_id': getattr(ent, 'id', None),
                'message_id': j['id'],
                'date': j['date'],
                'type': n.get('type'),
                'symbol': n.get('symbol'),
                'entry': n.get('entry'),
                'targets': n.get('targets'),
                'stop': n.get('stop'),
                'leverage': n.get('leverage'),
                'source': title,
                'raw_text': j['text'],
                'has_media': j['has_media'],
                'contains_link': j['contains_link'],
                'sender_id': j.get('sender_id'),
                'spam_flag': j.get('spam_flag'),
                'spam_reason': j.get('spam_reason'),
                'spam_score': j.get('spam_score'),
                'lang': j.get('lang')
            })
        ins, upd = upsert_signals(docs)
        print(f"Mongo: inserted={ins}, updated={upd} for '{title}'")


# main() оставлен для запуска из консоли — использует значения из config по умолчанию
async def main():
    client = TelegramClient(cfg.SESSION_NAME, int(cfg.API_ID), cfg.API_HASH)
    await client.connect()

    fid = await find_folder_id(client, None)
    print(f"Resolved FOLDER_ID = {fid}")

    if await client.is_user_authorized():
        print('Already authorized.')
        await parse_channels(client)
        await client.disconnect()
        return

    await client.send_code_request(PHONE)
    code = input('Enter the code you received: ').strip()

    try:
        await client.sign_in(phone=PHONE, code=code)
        print('Signed in successfully.')
        await parse_channels(client)
    except SessionPasswordNeededError:
        pwd = getpass.getpass('Two-step password: ')
        await client.sign_in(password=pwd)
        print('Signed in with 2FA.')
        await parse_channels(client)
    except PhoneNumberUnoccupiedError:
        print('Phone number not registered — creating new account.')
        first = input('First name: ').strip() or 'User'
        last = input('Last name (optional): ').strip() or None
        await client.sign_up(code=code, first_name=first, last_name=last)
        print('Account created.')
        await parse_channels(client)
    finally:
        await client.disconnect()

if __name__ == '__main__':
    asyncio.run(main())
def normalize_signal(text: str) -> Dict[str, Any]:
    t = (text or '')
    out: Dict[str, Any] = {}
    lower = t.lower()
    # type
    if 'long' in lower:
        out['type'] = 'LONG'
    elif 'short' in lower:
        out['type'] = 'SHORT'
    # symbol like ADA/USDT or $FHEUSDT
    import re as _re
    m = _re.search(r'([A-Z]{2,10})\/(USDT|USD|BTC)', t, _re.I)
    if m:
        out['symbol'] = (m.group(1).upper() + '/' + m.group(2).upper())
    else:
        m2 = _re.search(r'\$([A-Z]{2,15})', t)
        if m2:
            out['symbol'] = m2.group(1).upper() + '/USDT'
    # leverage
    m = _re.search(r'(Плечо|Leverage)\s*[:=]\s*(\d+)[xX]?', t)
    if m:
        out['leverage'] = int(m.group(2))
    # entry
    m = _re.search(r'(Вход|Entry)\s*[:=]\s*([0-9\.\s/\-]+)', t)
    if m:
        out['entry'] = m.group(2).strip()
    # targets
    m = _re.search(r'(Тейк[аи]?|Targets?)\s*[:=]\s*([0-9\.\s/\-\|]+)', t)
    if m:
        out['targets'] = m.group(2).strip()
    # stop
    m = _re.search(r'(Стоп|Stop|SL)\s*[:=]\s*([0-9\.]+)', t)
    if m:
        out['stop'] = m.group(2).strip()
    return out

def _num_str(s: str) -> Optional[str]:
    if not isinstance(s, str):
        s = str(s)
    s = s.strip().replace(' ', '')
    s = s.replace(',', '.')
    m = re.search(r'^\d+(?:\.\d+)?$', s)
    if m:
        return m.group(0)
    return None

def _normalize_symbol(s: str) -> Optional[str]:
    if not s:
        return None
    s = s.strip().upper().replace(' ', '')
    if '/' in s:
        parts = s.split('/')
        if len(parts)==2:
            return parts[0] + '/' + parts[1]
    if s.endswith('USDT') and '/' not in s and len(s)>5:
        return s[:-4] + '/USDT'
    return s

def apply_channel_templates(text: str, tpl: Optional[Dict[str, List[str]]]) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    if not tpl:
        return out
    def find_any(pl: List[str]) -> Optional[re.Match]:
        for p in pl:
            try:
                rx = re.compile(p, re.I | re.M)
            except Exception:
                continue
            m = rx.search(text or '')
            if m:
                return m
        return None
    def findall_any(pl: List[str]) -> List[str]:
        vals: List[str] = []
        for p in pl:
            try:
                rx = re.compile(p, re.I | re.M)
            except Exception:
                continue
            for m in rx.findall(text or ''):
                if isinstance(m, tuple):
                    for g in m:
                        if isinstance(g, str):
                            vals.append(g)
                elif isinstance(m, str):
                    vals.append(m)
        return vals
    tickers = tpl.get('ticker') or []
    if tickers:
        m = find_any(tickers)
        if m:
            val = None
            if 'symbol' in m.groupdict():
                val = m.group('symbol')
            elif m.lastindex:
                val = m.group(1)
            else:
                val = m.group(0)
            out['symbol'] = _normalize_symbol(val or '')
    dirs = tpl.get('direction') or []
    if dirs:
        m = find_any(dirs)
        if m:
            raw = (m.groupdict().get('dir') or (m.group(1) if m.lastindex else m.group(0) or '')).lower()
            if any(x in raw for x in ['short','шорт','sell','📉','⬇']):
                out['type'] = 'SHORT'
            elif any(x in raw for x in ['long','лонг','buy','📈','⬆']):
                out['type'] = 'LONG'
    entries = tpl.get('entry') or []
    if entries:
        m = find_any(entries)
        if m:
            raw = m.groupdict().get('entry') or (m.group(1) if m.lastindex else m.group(0))
            ns = _num_str(str(raw))
            if not ns:
                nums = findall_any(entries)
                ns = _num_str(nums[0]) if nums else None
            if ns:
                out['entry'] = ns
    stops = tpl.get('stop') or []
    if stops:
        m = find_any(stops)
        if m:
            raw = m.groupdict().get('stop') or (m.group(1) if m.lastindex else m.group(0))
            ns = _num_str(str(raw))
            if ns:
                out['stop'] = ns
    tps = tpl.get('take_profit') or []
    if tps:
        vals = findall_any(tps)
        nums = []
        for v in vals:
            ns = _num_str(str(v))
            if ns:
                nums.append(ns)
        if nums:
            out['targets'] = ', '.join(nums)
    mults = tpl.get('multiplier') or []
    if mults:
        m = find_any(mults)
        if m:
            raw = m.groupdict().get('mult') or (m.group(1) if m.lastindex else m.group(0))
            raw = str(raw).lower().replace('x','').replace('х','')
            raw = raw.strip()
            out['leverage'] = raw
    for k in list(out.keys()):
        if out.get(k) is None:
            del out[k]
    return out
