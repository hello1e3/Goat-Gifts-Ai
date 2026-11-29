"""Best-effort feed of gifts upgraded to collectible NFTs.

The public guest stream is useful for discovery, but is not a price oracle.  We
only attach a floor when our own fresh marketplace cache contains comparable
active listings and never turn that floor into guaranteed profit.
"""
import asyncio
from datetime import UTC, datetime
import json
import logging

import aiohttp

from goat.db import query, rows

log = logging.getLogger(__name__)
STREAM = "wss://live.see.tg/v1/ws"


def _text(value):
    if isinstance(value, dict):
        return str(value.get("name") or value.get("title") or "")
    return str(value or "")


def _event_time(value):
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return datetime.now(UTC)


async def store_upgrade(conn, payload):
    outer = payload.get("gift") or payload.get("data") or {}
    gift = outer.get("details") or outer
    number = gift.get("num") or gift.get("number")
    try:
        number = int(number) if number is not None else None
    except (TypeError, ValueError):
        number = None
    title, model = _text(gift.get("title") or gift.get("collection")), _text(gift.get("model"))
    backdrop = _text(gift.get("backdrop") or gift.get("background"))
    symbol = _text(gift.get("pattern") or gift.get("symbol"))
    slug = str(gift.get("slug") or "") or None
    if slug and number and not slug.lower().endswith(f"-{number}"):
        slug = f"{slug}-{number}"
    external_id = str(gift.get("id") or slug or f"{title}:{number}:{payload.get('at')}")
    if not title:
        return None

    # A defensible liquidity indicator: current depth of matching active asks,
    # not an invented resale probability.
    comparable = await rows(conn, '''
        select l.price,l.currency,g.model,g.backdrop,g.symbol from market_listings l
        join gifts g on g.id=l.gift_id where l.active
          and l.observed_at>now()-interval '15 minutes'
          and lower(g.title)=lower(:title)
          and (:model='' or lower(g.model)=lower(:model))
        order by l.price limit 50
    ''', title=title, model=model)
    exact = [r for r in comparable if (not backdrop or r["backdrop"].lower() == backdrop.lower())
             and (not symbol or r["symbol"].lower() == symbol.lower())]
    usable = [r for r in (exact or comparable) if r["currency"] == "GRAM"]
    floor = min((r["price"] for r in usable), default=None)
    score = min(100, len(exact) * 18 + len(comparable) * 4)
    row = await rows(conn, '''
        insert into gift_upgrades(source,external_id,event_at,title,slug,gift_number,model,backdrop,
          symbol,owner_name,image,market_floor,matched_listings,liquidity_score,raw)
        values('see.tg',:external,:event,:title,:slug,:number,:model,:backdrop,:symbol,:owner,:image,
          :floor,:matched,:score,cast(:raw as jsonb)) on conflict(source,external_id) do nothing returning id
    ''', external=external_id, event=_event_time(payload.get("at")), title=title, slug=slug, number=number,
        model=model, backdrop=backdrop, symbol=symbol,
        owner=_text(gift.get("owner_name") or gift.get("owner") or outer.get("owner_name") or outer.get("owner")),
        image=str(gift.get("image") or "") or None, floor=floor, matched=len(usable), score=score,
        raw=json.dumps(payload, ensure_ascii=False, default=str))
    if not row:
        return None
    upgrade_id = row[0]["id"]
    await query(conn, '''
      insert into notification_deliveries(user_id,dedupe,payload)
      select u.id,'upgrade:'||:external,jsonb_build_object('fresh_upgrade',:upgrade)
      from users u join access_grants a on a.user_id=u.id
      left join user_settings s on s.user_id=u.id
      where a.revoked_at is null and (a.ends_at is null or a.ends_at>now())
        and coalesce((s.prefs->>'upgrade_alerts')::boolean,true)
        and :score>=coalesce((s.prefs->>'upgrade_min_liquidity')::integer,20)
      group by u.id on conflict(user_id,dedupe) do nothing
    ''', external=external_id, upgrade=upgrade_id, score=score)
    return upgrade_id


async def watch_upgrades(db, url=STREAM):
    delay = 1
    while True:
        try:
            async with db.lease(710004) as leader:
                if not leader:
                    await asyncio.sleep(10)
                    continue
                timeout = aiohttp.ClientTimeout(total=None, connect=15, sock_read=75)
                async with aiohttp.ClientSession(timeout=timeout) as session:
                    async with session.ws_connect(url, heartbeat=25) as ws:
                        await ws.send_json({"type": "subscribe", "events": ["new"]})
                        delay = 1
                        async with db.transaction() as conn:
                            await query(conn, '''insert into system_health(component,status,checked_at)
                              values('Fresh upgrades','online',now()) on conflict(component) do update
                              set status=excluded.status,checked_at=excluded.checked_at''')
                        async for message in ws:
                            if message.type != aiohttp.WSMsgType.TEXT:
                                continue
                            data = json.loads(message.data)
                            if data.get("type") == "event" and data.get("event") == "new":
                                async with db.transaction() as conn:
                                    inserted = await store_upgrade(conn, data)
                                    await query(conn, '''insert into system_settings(key,value)
                                      values('upgrade_diagnostics',jsonb_build_object(
                                        'last_event_at',now(),'last_inserted',:inserted,'source','see.tg'))
                                      on conflict(key) do update set value=excluded.value''', inserted=inserted)
                                    await query(conn, "update system_health set checked_at=now(),status='online' where component='Fresh upgrades'")
                                    await query(conn, "delete from gift_upgrades where event_at<now()-interval '7 days'")
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("Fresh upgrades stream disconnected")
            try:
                async with db.transaction() as conn:
                    await query(conn, '''insert into system_health(component,status,checked_at)
                      values('Fresh upgrades','unavailable',now()) on conflict(component) do update
                      set status=excluded.status,checked_at=excluded.checked_at''')
            except Exception:
                pass
            await asyncio.sleep(delay)
            delay = min(delay * 2, 60)
