"""
screening/scripts/run_theme_scoring.py

주도 테마 탐지 — 테마 점수 계산·저장 (SCREENING-PATCH 025)

정기 실행(GitHub Actions)에서 '주도 테마 데이터 수집'(theme_collect.py) 뒤에 돈다. 하는 일:
  1. daily_market_data(최근 30거래일)와 theme_members(핵심/연관), us_daily_prices를 읽는다.
  2. theme_lib로 테마 점수·3일 평균 순위·단계·새 진입/늦은 진입, 3종목(대표·대장·수급주도), 수급 배지,
     연관 종목 동조성, 묶음 테마 상태, 미국 짝(사실만)을 계산한다.
  3. 결과를 theme_daily, theme_daily_picks, theme_bundle_daily, theme_stock_sync에 저장한다.
     theme_stock_sync는 daily_market_data에 남아 있는 기간(30거래일)만 남긴다.

KIS를 부르지 않는다(토큰 발급·사용 없음). Supabase만 쓴다.

실행:
    cd screening
    python scripts/run_theme_scoring.py                     # 정기 실행용: 가장 최근 거래일 1일 계산·저장
    python scripts/run_theme_scoring.py --dry-run           # 읽기와 계산만(쓰기 없음), 결과 출력
    python scripts/run_theme_scoring.py --backfill 20       # 지난 20거래일 계산·저장(첫 실행 되채우기, DB 쓰기 승인 받고)
    python scripts/run_theme_scoring.py --date 2026-12-11   # 그날 하루
    옵션: --out 폴더(계산 결과 CSV 저장), --holdings-json 파일(시험용: 구성종목 파일로 소속 계산)
"""

import argparse
import json
import os
from datetime import datetime, timedelta, timezone

import pandas as pd
from dotenv import load_dotenv
from supabase import create_client

import theme_lib as L
from theme_common import compute_membership, load_dictionary

load_dotenv()

KST = timezone(timedelta(hours=9))
PAGE = 1000   # PostgREST 한 번에 최대 1,000행 (함정 2)

ROLE_KO = {"rep": "대표", "leader": "대장", "flow": "수급"}


def bundle_rule(req_ranks, opt_ranks):
    """묶음 테마가 '켜졌다'고 보는 기준(SCREENING-PATCH 025, 2026-12-14 사용자 확정): 필수 구성 테마의 과반
    (2개 중 2, 3개 중 2, 4개 중 3)이 상위 10위 안. 선택 테마(괄호 안 테마)는 켜짐 판단에 쓰지 않고 표시만 한다."""
    need = len(req_ranks) // 2 + 1
    return sum(1 for r in req_ranks if r is not None and r <= L.BUNDLE_TOP) >= need


# ---------------------------------------------------------------- 공통
def notice(title, msg):
    print(f"::notice title={title}::{msg}")


def warn(title, msg):
    print(f"::warning title={title}::{msg}")


def get_client():
    url, key = os.getenv("SUPABASE_URL"), os.getenv("SUPABASE_SERVICE_ROLE_KEY")
    if not url or not key:
        raise RuntimeError("SUPABASE_URL / SUPABASE_SERVICE_ROLE_KEY가 없습니다 (screening/.env 또는 환경변수).")
    return create_client(url, key)


def tbl(client, name):
    return client.schema("screening").table(name)


def select_all(client, name, columns, order=None):
    """1,000행 제한을 넘는 표도 끝까지 읽는다 (함정 2). 쪽 나눔이 흔들리지 않게 order로 정렬한다."""
    rows, start = [], 0
    while True:
        q = tbl(client, name).select(columns)
        for col in (order or []):
            q = q.order(col)
        part = q.range(start, start + PAGE - 1).execute().data
        rows.extend(part)
        if len(part) < PAGE:
            return rows
        start += PAGE


def in_batches(rows, n=500):
    for i in range(0, len(rows), n):
        yield rows[i:i + n]


def drop_premarket_us(us):
    """미국 장이 끝나기 전에 받은 행을 뺀다 (SCREENING-PATCH 026).
    정기 수집(KST 16:15 이후)은 미국 전날 장 마감 뒤라서, 받은 날(KST)이 거래일보다 뒤인 행만 확정 종가다.
    받은 날 = 거래일인 행(맨 끝 행)은 미국 장 시작 전 값이다. 다음 날 수집이 성공하면 확정값으로 덮이지만,
    수집이 실패한 날에는 그대로 남아 계산일 기준(theme_lib.us_facts)만으로는 걸러지지 않는다(2026-12-15 사례).
    반환: (거른 표, 뺀 행 수, 마지막으로 받은 날 KST)"""
    if us.empty:
        return us, 0, None
    got = pd.to_datetime(us.collected_at, utc=True).dt.tz_convert(KST).dt.strftime("%Y-%m-%d")
    keep = got > us.trade_date.astype(str)
    return us[keep].drop(columns="collected_at"), int((~keep).sum()), got.max()


# ---------------------------------------------------------------- 계산
def compute_day(P, TH, R, us, dictionary, date):
    """하루치 저장할 행들."""
    i = P.dates.index(date)
    Rd = R[R.date == date]
    us_by_theme = L.us_facts(us, TH, date, dictionary["us"].get("benchmark", "SPY"))
    sync_rows, label_by_code = L.stock_sync(P, TH, i)

    daily, picks = [], []
    for r in Rd.itertuples():
        fl = L.theme_flow(P, TH, i, r.theme)
        u = us_by_theme.get(r.theme, {})
        daily.append(dict(
            trade_date=date, theme=r.theme, theme_group=TH.group.get(r.theme),
            score=L._f(r.score, 2), score3=L._f(r.score3, 2), rank=int(r.rank),
            rank_prev=None if pd.isna(r.rank_prev) else int(r.rank_prev),
            stage=r.stage, entry_flag=r.entry_flag if isinstance(r.entry_flag, str) else None,
            ex5=L._f(r.ex5, 2), ex10=L._f(r.ex10, 2), ex10_rel=L._f(r.ex10_rel, 2),
            flow_breadth=L._f(r.flow_breadth), flow_int=L._f(r.flow_int), above_ma=L._f(r.above_ma),
            vol_surge=L._f(r.vol_surge), attn=L._f(r.attn), linked_w=L._f(r.linked_w),
            n_members=int(r.n_members), n_used=int(r.n_used), n_universe=fl.get("n_universe", 0),
            f_net=L._f(fl.get("f_net"), 0), i_net=L._f(fl.get("i_net"), 0), tv_sum=L._f(fl.get("tv_sum"), 0),
            f_ratio5=L._f(fl.get("f_ratio5")), i_ratio5=L._f(fl.get("i_ratio5")), flow_badge=fl.get("flow_badge"),
            us_pair=u.get("us_pair"), us_asof=u.get("us_asof"), us_ret1=u.get("us_ret1"),
            us_ret5=u.get("us_ret5"), us_rel5=u.get("us_rel5")))
        for p in L.theme_picks(P, TH, i, r.theme, label_by_code):
            picks.append(dict(trade_date=date, theme=r.theme, **p))
    bundles = [dict(trade_date=date, bundle=b["bundle"], ranks=b["ranks"], n_required=b["n_required"],
                    n_hit=b["n_hit"], n_optional_hit=b["n_optional_hit"], is_on=b["is_on"])
               for b in L.bundle_states(Rd, dictionary, bundle_rule)]
    sync = [dict(trade_date=date, **s) for s in sync_rows]
    return daily, picks, bundles, sync


def print_day(daily, picks, bundles, top=10):
    d = daily[0]["trade_date"]
    print(f"\n== {d} 상위 {top} (3일 평균 점수) ==")
    by = {}
    for p in picks:
        by.setdefault(p["theme"], []).append(p)
    for r in sorted(daily, key=lambda x: x["rank"])[:top]:
        flag = {"new": " [새 진입]", "late": " [늦은 진입]"}.get(r["entry_flag"], "")
        chg = "" if r["rank_prev"] is None else f"({r['rank_prev'] - r['rank']:+d})"
        ps = " / ".join(f"{ROLE_KO[p['pick_role']]} {p['stock_name']}" + (" 많이오름" if p["hot"] else "")
                        for p in by.get(r["theme"], []))
        us = f" 미국 {r['us_pair']} 5일 {r['us_rel5']:+.1f}%p" if r["us_rel5"] is not None else ""
        print(f"{r['rank']:>2}{chg:<5} {r['theme']:<10} {r['score3']:5.1f} {r['stage']} 10일 {r['ex10']:+.1f}% "
              f"{r['flow_badge'] or '-'}{flag}{us}\n        {ps}")
    print("묶음: " + " | ".join(f"{b['bundle']} {'켜짐' if b['is_on'] else '-'}({b['n_hit']}/{b['n_required']})"
                              for b in bundles))
    flags = [f"{r['theme']}({'새 진입' if r['entry_flag'] == 'new' else '늦은 진입'}, {r['stage']})"
             for r in daily if r["entry_flag"]]
    if flags:
        print("알림: " + ", ".join(flags))


# ---------------------------------------------------------------- 저장
def save(client, daily, picks, bundles, sync, dates, keep_from):
    for d in dates:   # 다시 계산하면 그날 것을 통째로 바꾼다(3종목·동조성은 행 수가 바뀔 수 있음)
        tbl(client, "theme_daily_picks").delete().eq("trade_date", d).execute()
        tbl(client, "theme_stock_sync").delete().eq("trade_date", d).execute()
    for b in in_batches(daily):
        tbl(client, "theme_daily").upsert(b, on_conflict="trade_date,theme").execute()
    for b in in_batches(picks):
        tbl(client, "theme_daily_picks").insert(b).execute()
    for b in in_batches(bundles):
        tbl(client, "theme_bundle_daily").upsert(b, on_conflict="trade_date,bundle").execute()
    for b in in_batches(sync):
        tbl(client, "theme_stock_sync").insert(b).execute()
    # 동조성 표시는 원본(daily_market_data)이 남아 있는 30거래일만 보관
    tbl(client, "theme_stock_sync").delete().lt("trade_date", keep_from).execute()


# ---------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="DB 쓰기 없이 읽기·계산만")
    ap.add_argument("--date", help="이 날 하루를 계산 (기본: 가장 최근 거래일)")
    ap.add_argument("--backfill", type=int, help="최근 N거래일을 계산(첫 실행 되채우기)")
    ap.add_argument("--out", help="계산 결과 CSV를 저장할 폴더")
    ap.add_argument("--holdings-json", help="(시험용) 구성종목 파일로 테마 소속을 계산 {etf: {holdings: [[코드,이름,비중],...]}}")
    args = ap.parse_args()

    now = datetime.now(KST)
    print(f"[시작] {now.isoformat()}" + (" — 시험 모드(쓰기 없음)" if args.dry_run else ""))
    dictionary = load_dictionary()
    client = get_client()

    dmd = pd.DataFrame(select_all(client, "daily_market_data",
                                  "trade_date,stock_code,close_price,change_rate,volume,trading_value,"
                                  "foreign_net_buy,inst_net_buy", order=["trade_date", "stock_code"]))
    P = L.Panel(dmd)
    if P.dropped_dates:
        warn("수집이 덜 된 날 제외", ", ".join(P.dropped_dates))
    print(f"[원본] daily_market_data {len(dmd)}행, 쓸 날 {len(P.dates)}일 ({P.dates[0]} ~ {P.dates[-1]})")

    if args.holdings_json:
        raw = json.load(open(args.holdings_json, encoding="utf-8"))
        holdings = {e: [tuple(x) for x in v["holdings"]] for e, v in raw.items()}
        valid = {r["stock_code"] for r in select_all(client, "stock_master", "stock_code", order=["stock_code"])}
        members, _ = compute_membership(dictionary, holdings, valid_codes=valid)
        print(f"[소속] 시험용 구성종목 파일 {args.holdings_json}: {len(members)}행")
    else:
        members = select_all(client, "theme_members", "theme,stock_code,stock_name,role,source,avg_weight_pct",
                             order=["theme", "stock_code"])
        print(f"[소속] theme_members {len(members)}행")
    if not members:
        warn("테마 소속 없음", "theme_members가 비어 있어 계산을 건너뜁니다.")
        return
    TH = L.Themes(members, dictionary, P)
    us, n_pre, us_got = drop_premarket_us(pd.DataFrame(select_all(
        client, "us_daily_prices", "symbol,trade_date,close_price,collected_at", order=["symbol", "trade_date"])))
    print(f"[미국] us_daily_prices {len(us)}행 사용, 장 시작 전 값 {n_pre}행 뺌, 마지막으로 받은 날 {us_got or '-'}")

    R = L.score_all(P, TH)
    computable = sorted(R.date.unique())
    if args.backfill:
        full = [d for d in computable if P.dates.index(d) >= L.FIRST_INDEX + 2]   # 3일 평균이 다 찬 날부터
        targets = full[-args.backfill:]
    elif args.date:
        if args.date not in computable:
            raise SystemExit(f"{args.date}는 계산할 수 없는 날입니다(가능: {computable[0]} ~ {computable[-1]}).")
        targets = [args.date]
    else:
        targets = [computable[-1]]
        if targets[0] != now.date().isoformat():
            warn("오늘 데이터 아님", f"가장 최근 거래일 {targets[0]}로 계산합니다(오늘 {now.date()}).")
        if us_got and us_got < now.date().isoformat():
            warn("미국 시세 갱신 안 됨", f"마지막으로 받은 날 {us_got}. 미국 짝은 그때까지의 확정 종가로만 계산합니다"
                                       "(앞 step '주도 테마 데이터 수집' 로그 확인).")
    print(f"[계산] 테마 {len(TH.list)}개, 점수 계산 가능 {computable[0]} ~ {computable[-1]} ({len(computable)}일), "
          f"저장 대상 {targets[0]} ~ {targets[-1]} ({len(targets)}일)")

    daily, picks, bundles, sync = [], [], [], []
    for d in targets:
        a, b, c, e = compute_day(P, TH, R, us, dictionary, d)
        daily += a; picks += b; bundles += c; sync += e
    last = [r for r in daily if r["trade_date"] == targets[-1]]
    print_day(last, [p for p in picks if p["trade_date"] == targets[-1]],
              [b for b in bundles if b["trade_date"] == targets[-1]])
    alerts = [r for r in last if r["entry_flag"]]
    if alerts and not args.dry_run:
        notice("주도 테마 새 진입", ", ".join(f"{r['theme']}({'새 진입' if r['entry_flag'] == 'new' else '늦은 진입·주의'}, "
                                         f"{r['rank']}위, {r['stage']})" for r in alerts))
    print(f"[결과] theme_daily {len(daily)}행, 3종목 {len(picks)}행, 묶음 {len(bundles)}행, 동조성 {len(sync)}행")

    # DB로 보낼 수 있는 값인지 미리 확인(numpy 숫자·NaN이 섞이면 여기서 멈춘다, 시험 모드에서도 확인됨)
    json.dumps(daily + picks + bundles + sync, allow_nan=False)

    if args.out:
        os.makedirs(args.out, exist_ok=True)
        R.to_csv(os.path.join(args.out, "theme_scores_all.csv"), index=False, encoding="utf-8-sig")
        for name, rows in (("theme_daily", daily), ("theme_daily_picks", picks),
                           ("theme_bundle_daily", bundles), ("theme_stock_sync", sync)):
            pd.DataFrame(rows).to_csv(os.path.join(args.out, f"{name}.csv"), index=False, encoding="utf-8-sig")
        print(f"[CSV] {args.out}")

    if args.dry_run:
        print("[완료] 시험 모드라 저장하지 않음")
        return
    save(client, daily, picks, bundles, sync, targets, P.dates[0])
    print(f"[완료] {datetime.now(KST).isoformat()} 저장")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        print(f"::error title=주도 테마 점수 계산 실패::{type(e).__name__}: {e}")
        raise
