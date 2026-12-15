"""
screening/scripts/theme_collect.py

주도 테마 탐지 — 데이터 수집 (SCREENING-PATCH 024)

정기 실행(GitHub Actions)에서 일별 데이터 수집·스크리닝 뒤에 돈다. 하는 일:
  1. ETF 목록 갱신: 그날 받은 마스터 파일(data/stock_master_excluded.csv)의 ETF로 etf_list를 갱신하고,
     사전 밖인데 이름에 테마 낱말이 있는 새 ETF를 알린다(자동 추가 안 함). KIS 불필요.
  2. 미국 짝 ETF·종목 일봉: KIS 해외시세(HHDFS76240000)로 최근 100거래일을 받아 us_daily_prices에 덮어쓴다(매일).
  3. ETF 구성종목: 마지막으로 받은 지 7일 이상 지났으면 KIS(FHKST121600C0)로 받아 etf_holdings에 저장하고,
     최근 8회치만 남긴다.
  4. 테마 소속 다시 계산: 최신 구성종목 + 테마 사전으로 핵심/연관을 계산해 theme_members를 갱신하고,
     바뀐 것을 theme_member_changes에 남긴다(매일, 사전을 고친 경우도 반영됨).

KIS 토큰: **새로 발급하지 않는다.** 같은 job의 앞 수집 step이 남긴 당일 캐시 토큰만 쓴다
(kis_common.get_cached_token_only). 캐시가 없으면 2·3번을 건너뛴다.

실행:
    cd screening
    python scripts/theme_collect.py              # 정기 실행용
    python scripts/theme_collect.py --dry-run    # KIS 호출·DB 쓰기 없이 읽기와 계산만 (PC 시험용)
    python scripts/theme_collect.py --dry-run --holdings-json 파일   # 구성종목을 파일에서 읽어 소속 계산 시험
"""

import argparse
import csv
import json
import os
import re
import sys
from datetime import date, datetime, timedelta, timezone

from dotenv import load_dotenv
from supabase import create_client

import kis_common as K
from theme_common import compute_membership, dictionary_etf_codes, load_dictionary

load_dotenv()

KST = timezone(timedelta(hours=9))
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
MASTER_EXCLUDED_CSV = os.path.join(SCRIPT_DIR, "..", "data", "stock_master_excluded.csv")

HOLDINGS_REFRESH_DAYS = 7     # 구성종목을 마지막으로 받은 지 이 일수 이상이면 다시 받음
HOLDINGS_KEEP_SNAPSHOTS = 8   # etf_holdings에 남길 수집 회차
HOLDINGS_MIN_OK_RATIO = 0.8   # 받기 성공한 ETF가 이 비율 미만이면 그 회차는 저장하지 않음
PAGE = 1000                   # PostgREST 한 번에 최대 1,000행 (함정 2)

ETF_URL = f"{K.BASE_URL}/uapi/etfetn/v1/quotations/inquire-component-stock-price"
ETF_TR = "FHKST121600C0"
US_URL = f"{K.BASE_URL}/uapi/overseas-price/v1/quotations/dailyprice"
US_TR = "HHDFS76240000"


# ---------------------------------------------------------------- 공통
def notice(title, msg):
    print(f"::notice title={title}::{msg}")


def warn(title, msg):
    print(f"::warning title={title}::{msg}")


def today_kst():
    return datetime.now(KST).date()


def get_client():
    url, key = os.getenv("SUPABASE_URL"), os.getenv("SUPABASE_SERVICE_ROLE_KEY")
    if not url or not key:
        raise RuntimeError("SUPABASE_URL / SUPABASE_SERVICE_ROLE_KEY가 없습니다 (screening/.env 또는 환경변수).")
    return create_client(url, key)


def tbl(client, name):
    return client.schema("screening").table(name)


def select_all(client, name, columns, **eq):
    """1,000행 제한을 넘는 표도 끝까지 읽는다 (함정 2)."""
    rows, start = [], 0
    while True:
        q = tbl(client, name).select(columns)
        for k, v in eq.items():
            q = q.eq(k, v)
        part = q.range(start, start + PAGE - 1).execute().data
        rows.extend(part)
        if len(part) < PAGE:
            return rows
        start += PAGE


def in_batches(rows, n=500):
    for i in range(0, len(rows), n):
        yield rows[i:i + n]


def kis_headers(token, tr_id):
    return {"content-type": "application/json; charset=utf-8", "authorization": f"Bearer {token}",
            "appkey": K.APP_KEY, "appsecret": K.APP_SECRET, "tr_id": tr_id, "custtype": "P"}


def to_float(x):
    try:
        return float(str(x).replace(",", ""))
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------------- 1. ETF 목록
def read_master_etfs():
    """그날 마스터 파일의 ETF(증권그룹구분코드 EF) → {코드: 이름}. 파일이 없거나 오늘 것이 아니면 None."""
    if not os.path.exists(MASTER_EXCLUDED_CSV):
        return None, "마스터 파일(stock_master_excluded.csv)이 없음"
    mdate = datetime.fromtimestamp(os.path.getmtime(MASTER_EXCLUDED_CSV), KST).date()
    out = {}
    with open(MASTER_EXCLUDED_CSV, encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            if r.get("증권그룹구분코드") == "EF":
                out[r["종목코드"].strip()] = r["종목명"].strip()
    note = None if mdate == today_kst() else f"마스터 파일이 오늘 것이 아님({mdate})"
    return out, note


def update_etf_list(client, dictionary, master, today, dry_run):
    dict_etfs = dictionary_etf_codes(dictionary)
    alert = dictionary["new_etf_alert"]
    kw = alert["keywords"]
    ex = re.compile(alert["exclude_pattern"])

    # {코드: 처음 본 날}. 이미 있는 ETF도 first_seen을 원래 값 그대로 함께 보낸다(SCREENING-PATCH 026).
    # upsert는 Postgres에서 "넣기, 겹치면 고쳐 쓰기"라서, 겹침을 따지기 전에 넣을 행의 빈 칸(NOT NULL)부터 검사한다.
    # first_seen을 빼고 보내면 이미 있는 ETF라도 빈 칸 오류로 묶음 전체가 실패한다(2026-12-15 정기 실행).
    existing = {r["etf_code"]: r["first_seen"] for r in select_all(client, "etf_list", "etf_code,first_seen")}
    initial = not existing
    new_rows, old_rows, candidates = [], [], []
    for code, name in master.items():
        is_cand = code not in dict_etfs and any(k in name for k in kw) and not ex.search(name)
        row = dict(etf_code=code, etf_name=name, last_seen=today.isoformat(),
                   in_dictionary=code in dict_etfs, theme_candidate=is_cand,
                   updated_at=datetime.now(timezone.utc).isoformat())
        if code in existing:
            old_rows.append(dict(row, first_seen=existing[code] or today.isoformat()))
        else:
            new_rows.append(dict(row, first_seen=today.isoformat()))
            if is_cand and not initial:
                candidates.append(f"{name}({code})")

    missing = [f"{n}({c})" for c, n in dict_etfs.items() if c not in master]
    print(f"[ETF 목록] 마스터 ETF {len(master)}개, 새로 본 ETF {len(new_rows)}개"
          + (" (첫 실행이라 알림 없음)" if initial else ""))
    if candidates:
        notice("새 테마 ETF 후보", f"{len(candidates)}개: " + ", ".join(candidates[:20]) + " — 사전 추가 여부를 사람이 판단")
    if missing:
        warn("사전 ETF가 마스터에 없음", f"{len(missing)}개(상장폐지 추정, 구성종목 받기에서 뺌): " + ", ".join(missing[:20]))

    if not dry_run:
        for b in in_batches(new_rows):
            tbl(client, "etf_list").upsert(b, on_conflict="etf_code").execute()
        for b in in_batches(old_rows):   # first_seen은 원래 값을 다시 보내므로 바뀌지 않는다
            tbl(client, "etf_list").upsert(b, on_conflict="etf_code").execute()
    return [c for c in dict_etfs if c in master]


# ---------------------------------------------------------------- 2. 미국 일봉
def collect_us(client, dictionary, token, limiter, dry_run):
    exch = dictionary["us"]["exchange"]
    rows, failed = [], []
    for sym, ex in exch.items():
        d = K.call_kis_api("GET", US_URL, kis_headers(token, US_TR),
                           {"AUTH": "", "EXCD": ex, "SYMB": sym, "GUBN": "0", "BYMD": "", "MODP": "1"},
                           rate_limiter=limiter)
        out = [r for r in ((d or {}).get("output2") or []) if re.fullmatch(r"\d{8}", r.get("xymd") or "")]
        if not d or d.get("rt_cd") != "0" or not out:
            failed.append(f"{sym}({ex}): {(d or {}).get('msg1', '호출 실패')[:30]}")
            continue
        for r in out:
            ymd = r["xymd"]
            vol = to_float(r.get("tvol"))
            rows.append(dict(symbol=sym, trade_date=f"{ymd[:4]}-{ymd[4:6]}-{ymd[6:]}", exchange=ex,
                             close_price=to_float(r.get("clos")), change_rate=to_float(r.get("rate")),
                             volume=int(vol) if vol is not None else None, trade_value=to_float(r.get("tamt")),
                             collected_at=datetime.now(timezone.utc).isoformat()))
    latest = max((r["trade_date"] for r in rows), default="-")
    print(f"[미국] {len(exch) - len(failed)}/{len(exch)}종목, {len(rows)}행, 최근 거래일 {latest}")
    if failed:
        warn("미국 시세 일부 실패", f"{len(failed)}개: " + "; ".join(failed[:10]))
    if not dry_run:
        for b in in_batches(rows):
            tbl(client, "us_daily_prices").upsert(b, on_conflict="symbol,trade_date").execute()
    return len(exch) - len(failed)


# ---------------------------------------------------------------- 3. ETF 구성종목
def holdings_dates(client, limit):
    """etf_holdings의 수집 회차(날짜)를 최근 것부터 최대 limit개."""
    dates, upper = [], None
    for _ in range(limit):
        q = tbl(client, "etf_holdings").select("as_of_date").order("as_of_date", desc=True).limit(1)
        if upper:
            q = q.lt("as_of_date", upper)
        r = q.execute().data
        if not r:
            break
        upper = r[0]["as_of_date"]
        dates.append(upper)
    return dates


def collect_holdings(client, etf_codes, names, token, limiter, today, dry_run):
    last = holdings_dates(client, 1)
    if last and (today - date.fromisoformat(last[0])).days < HOLDINGS_REFRESH_DAYS:
        print(f"[ETF 구성] 마지막 수집 {last[0]} → {HOLDINGS_REFRESH_DAYS}일이 안 지나 이번엔 받지 않음")
        return False
    print(f"[ETF 구성] 마지막 수집 {last[0] if last else '없음'} → {len(etf_codes)}개 ETF 받기")
    rows, meta, failed = [], {}, []
    for code in etf_codes:
        d = K.call_kis_api("GET", ETF_URL, kis_headers(token, ETF_TR),
                           {"FID_COND_MRKT_DIV_CODE": "J", "FID_INPUT_ISCD": code, "FID_COND_SCR_DIV_CODE": "11216"},
                           rate_limiter=limiter)
        out2 = (d or {}).get("output2") or []
        if not d or d.get("rt_cd") != "0" or not out2:
            failed.append(f"{names.get(code, code)}({code})")
            continue
        seen = set()
        for h in out2:
            sc = (h.get("stck_shrn_iscd") or "").strip()
            if not sc or sc in seen:
                continue
            seen.add(sc)
            rows.append(dict(as_of_date=today.isoformat(), etf_code=code, stock_code=sc,
                             stock_name=(h.get("hts_kor_isnm") or "").strip(), weight_pct=to_float(h.get("etf_cnfg_issu_rlim"))))
        o1 = d.get("output1") or {}
        meta[code] = dict(aum_eok=to_float(o1.get("etf_ntas_ttam")), holdings_count=len(seen))
    ok = len(meta)
    print(f"[ETF 구성] 성공 {ok}/{len(etf_codes)}개, {len(rows)}행")
    if failed:
        warn("ETF 구성 일부 실패", f"{len(failed)}개: " + ", ".join(failed[:15]))
    if etf_codes and ok / len(etf_codes) < HOLDINGS_MIN_OK_RATIO:
        warn("ETF 구성 저장 안 함", f"성공 {ok}/{len(etf_codes)}개로 기준({HOLDINGS_MIN_OK_RATIO:.0%}) 미만. 이전 구성을 계속 씀")
        return False
    if dry_run:
        return False
    for b in in_batches(rows):
        tbl(client, "etf_holdings").upsert(b, on_conflict="as_of_date,etf_code,stock_code").execute()
    for code, m in meta.items():
        tbl(client, "etf_list").update(dict(m, holdings_as_of=today.isoformat())).eq("etf_code", code).execute()
    keep = holdings_dates(client, HOLDINGS_KEEP_SNAPSHOTS)
    if len(keep) == HOLDINGS_KEEP_SNAPSHOTS:
        tbl(client, "etf_holdings").delete().lt("as_of_date", keep[-1]).execute()
        print(f"[ETF 구성] {keep[-1]}보다 오래된 회차 정리 (최근 {HOLDINGS_KEEP_SNAPSHOTS}회만 남김)")
    return True


def load_latest_holdings(client):
    """ETF마다 가장 최근 회차의 구성종목. 최근 2회차 안에서 고른다(이번 회차에 실패한 ETF는 지난 회차로)."""
    dates = holdings_dates(client, 2)
    by_etf = {}
    for d in dates:   # 최근 회차부터
        part = {}
        for r in select_all(client, "etf_holdings", "etf_code,stock_code,stock_name,weight_pct", as_of_date=d):
            part.setdefault(r["etf_code"], []).append((r["stock_code"], r["stock_name"], float(r["weight_pct"] or 0)))
        for e, v in part.items():
            by_etf.setdefault(e, v)
    return by_etf, (dates[0] if dates else None)


# ---------------------------------------------------------------- 4. 테마 소속
def update_members(client, dictionary, holdings, today, dry_run):
    valid = {r["stock_code"] for r in select_all(client, "stock_master", "stock_code")}
    members, warnings = compute_membership(dictionary, holdings, valid_codes=valid)
    for w in warnings:
        warn("테마 소속 점검", w)
    old = {(r["theme"], r["stock_code"]): r for r in
           select_all(client, "theme_members", "theme,stock_code,stock_name,role")}
    new = {(m["theme"], m["stock_code"]): m for m in members}
    changes = []

    def change(k, name, kind, before, after):
        # 여러 행을 한 번에 넣을 때 열 이름이 모두 같아야 하므로 before/after를 항상 넣는다
        changes.append(dict(theme=k[0], stock_code=k[1], stock_name=name, change_type=kind,
                            before_value=before, after_value=after))

    if old:   # 첫 실행에는 모두 "추가"라 기록하지 않음
        for k, m in new.items():
            if k not in old:
                change(k, m["stock_name"], "added", None, m["role"])
            elif old[k]["role"] != m["role"]:
                change(k, m["stock_name"], "role_changed", old[k]["role"], m["role"])
        for k, r in old.items():
            if k not in new:
                change(k, r["stock_name"], "removed", r["role"], None)
    n_core = sum(m["role"] == "core" for m in members)
    print(f"[테마 소속] {len(dictionary['themes'])}개 테마, {len(members)}행(핵심 {n_core}, 연관 {len(members) - n_core}), "
          f"바뀐 것 {len(changes)}건" + (" (첫 실행이라 기록 안 함)" if not old else ""))
    for c in changes[:30]:
        print(f"    {c['change_type']:<12} {c['theme']} {c['stock_name']}({c['stock_code']}) "
              f"{c.get('before_value') or ''} → {c.get('after_value') or ''}")
    if dry_run:
        return members
    rows = [dict(m, updated_on=today.isoformat()) for m in members]
    for b in in_batches(rows):
        tbl(client, "theme_members").upsert(b, on_conflict="theme,stock_code").execute()
    for k in old:
        if k not in new:
            tbl(client, "theme_members").delete().eq("theme", k[0]).eq("stock_code", k[1]).execute()
    if changes:
        tbl(client, "theme_member_changes").insert(
            [dict(c, changed_on=today.isoformat()) for c in changes]).execute()
    return members


# ---------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="KIS 호출과 DB 쓰기 없이 읽기·계산만")
    ap.add_argument("--holdings-json", help="(시험용) 구성종목을 이 파일에서 읽음 {etf: {holdings: [[코드,이름,비중],...]}}")
    args = ap.parse_args()

    today = today_kst()
    print(f"[시작] {datetime.now(KST).isoformat()} (KST 기준일 {today})" + (" — 시험 모드(쓰기 없음)" if args.dry_run else ""))
    dictionary = load_dictionary()
    client = get_client()
    names = dictionary_etf_codes(dictionary)

    # 1. ETF 목록
    # 정기 실행에서는 같은 job의 '종목마스터 갱신' step이 오늘 파일을 만든다. 그 step이 실패하면 파일이 없다.
    master, note = read_master_etfs()
    if master is None:
        warn("ETF 목록", note + " — ETF 목록 갱신과 새 ETF 알림을 건너뛰고, 사전의 ETF를 모두 받기 대상으로 씀")
        etf_codes = list(names)
    else:
        if note:
            warn("ETF 목록", note)
        etf_codes = update_etf_list(client, dictionary, master, today, args.dry_run)

    # 2·3. KIS (캐시 토큰만, 새 발급 없음)
    token = None if args.dry_run else K.get_cached_token_only()
    if args.dry_run:
        print("[KIS] 시험 모드라 KIS를 부르지 않음 (미국 시세·ETF 구성 받기 건너뜀)")
    elif not token:
        warn("KIS 건너뜀", "오늘 캐시 토큰이 없어 미국 시세·ETF 구성 받기를 건너뜁니다(새 토큰 발급 방지).")
    else:
        limiter = K.RateLimiter(max_calls_per_sec=2)   # 실측 한도 초당 2건
        collect_us(client, dictionary, token, limiter, args.dry_run)
        collect_holdings(client, etf_codes, names, token, limiter, today, args.dry_run)

    # 4. 테마 소속
    if args.holdings_json:
        raw = json.load(open(args.holdings_json, encoding="utf-8"))
        holdings = {e: [tuple(x) for x in v["holdings"]] for e, v in raw.items()}
        src = args.holdings_json
    else:
        holdings, src = load_latest_holdings(client)
    if holdings:
        print(f"[테마 소속] 구성종목 출처: {src} (ETF {len(holdings)}개)")
        update_members(client, dictionary, holdings, today, args.dry_run)
    else:
        warn("테마 소속", "저장된 ETF 구성종목이 아직 없어 소속 계산을 건너뜀")

    print(f"[완료] {datetime.now(KST).isoformat()}")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        print(f"::error title=주도 테마 수집 실패::{type(e).__name__}: {e}")
        raise
