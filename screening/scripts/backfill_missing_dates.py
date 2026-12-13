"""
screening/scripts/backfill_missing_dates.py

수집이 빠진 날(예: 2026-11-19, 2026-12-07)의 daily_market_data를 되채운다.

- KIS 투자자매매동향(최근 약 30거래일)과 일별시세를 종목당 1번씩 불러, 지정한 날짜들의
  항목을 골라 정기 수집과 **같은 형식**으로 만든다(collect_daily_market_data.py의 함수 재사용).
- 지정한 날짜에 **행이 없는 종목만** 채운다. 이미 있는 행은 건드리지 않는다.
- 토큰은 kis_common.get_access_token()을 쓰므로, 오늘(KST) 이미 받은 토큰이 있으면 재사용한다.
- run_log에는 기록하지 않는다(정기 실행 기록과 섞이지 않게).

사용법 (screening 폴더에서):
    python scripts/backfill_missing_dates.py --dates 2026-11-19 2026-12-07 --dry-run --limit 5
        → 저장 없이 5종목만 조회해서 화면에 출력
    python scripts/backfill_missing_dates.py --dates 2026-11-19 2026-12-07 --verify-date 2026-11-20 --limit 20
        → 저장 없이, 이미 DB에 있는 날짜(11-20) 값을 같은 방법으로 다시 만들어 DB와 대조(검증용)
    python scripts/backfill_missing_dates.py --dates 2026-11-19 2026-12-07
        → 실제 저장 (DB 쓰기)
"""

import argparse
import sys
from datetime import datetime, timedelta

from collect_daily_market_data import (
    build_headers,
    calc_change_rate,
    fetch_stock_list,
    find_price_entry_by_date,
    get_supabase_client,
    save_rows,
)
from kis_common import BASE_URL, RateLimiter, call_kis_api, get_access_token, logger


def existing_codes(client, trade_date):
    """그 날짜에 이미 행이 있는 종목코드 집합 (1,000건씩 나눠 조회 — 함정 2)."""
    codes, offset = set(), 0
    while True:
        rows = (
            client.schema("screening").table("daily_market_data")
            .select("stock_code").eq("trade_date", trade_date)
            .range(offset, offset + 999).execute().data
        )
        codes.update(r["stock_code"] for r in rows)
        if len(rows) < 1000:
            return codes
        offset += 1000


def build_rows(token, limiter, stock_code, dates_yyyymmdd):
    """한 종목에 대해 지정 날짜들의 저장용 행을 만든다. 반환: {날짜: 행 또는 실패사유}"""
    result = {}
    trend = call_kis_api(
        "GET", f"{BASE_URL}/uapi/domestic-stock/v1/quotations/inquire-investor",
        build_headers(token, "FHKST01010900"),
        {"FID_COND_MRKT_DIV_CODE": "J", "FID_INPUT_ISCD": stock_code}, rate_limiter=limiter,
    )
    if not trend or not trend.get("output"):
        return {d: "투자자매매동향 없음" for d in dates_yyyymmdd}
    trend_by_date = {e.get("stck_bsop_date"): e for e in trend["output"]}

    start = (datetime.strptime(min(dates_yyyymmdd), "%Y%m%d") - timedelta(days=5)).strftime("%Y%m%d")
    end = (datetime.strptime(max(dates_yyyymmdd), "%Y%m%d") + timedelta(days=1)).strftime("%Y%m%d")
    price = call_kis_api(
        "GET", f"{BASE_URL}/uapi/domestic-stock/v1/quotations/inquire-daily-itemchartprice",
        build_headers(token, "FHKST03010100"),
        {"FID_COND_MRKT_DIV_CODE": "J", "FID_INPUT_ISCD": stock_code, "FID_INPUT_DATE_1": start,
         "FID_INPUT_DATE_2": end, "FID_PERIOD_DIV_CODE": "D", "FID_ORG_ADJ_PRC": "0"},
        rate_limiter=limiter,
    )
    price_list = (price or {}).get("output2") or []

    for d in dates_yyyymmdd:
        t = trend_by_date.get(d)
        if t is None or str(t.get("frgn_ntby_qty", "")).strip() == "":
            result[d] = "그날 투자자 데이터 없음(신규상장·거래정지 등)"
            continue
        p = find_price_entry_by_date(price_list, d)
        if p is None:
            result[d] = "그날 일별시세 없음"
            continue
        try:
            result[d] = {
                "trade_date": f"{d[0:4]}-{d[4:6]}-{d[6:8]}",
                "stock_code": stock_code,
                "foreign_net_buy": int(t["frgn_ntby_tr_pbmn"]) * 1_000_000,
                "inst_net_buy": int(t["orgn_ntby_tr_pbmn"]) * 1_000_000,
                "close_price": int(p["stck_clpr"]),
                "change_rate": calc_change_rate(p),
                "volume": int(p["acml_vol"]),
                "trading_value": int(p["acml_tr_pbmn"]),
            }
        except (KeyError, ValueError) as e:
            result[d] = f"필드 파싱 실패({e})"
    return result


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dates", nargs="+", required=True, help="되채울 날짜 YYYY-MM-DD (여러 개)")
    ap.add_argument("--dry-run", action="store_true", help="저장하지 않고 출력만")
    ap.add_argument("--limit", type=int, default=0, help="앞에서부터 N종목만 (시험용)")
    ap.add_argument("--verify-date", help="저장 없이, DB에 이미 있는 이 날짜 값을 다시 만들어 대조")
    args = ap.parse_args()

    client = get_supabase_client()
    targets = [r["stock_code"] for r in fetch_stock_list(client)]

    if args.verify_date:
        # 검증 모드: 이미 있는 날짜를 같은 방법으로 다시 만들어 DB 값과 비교 (저장 안 함)
        vd = args.verify_date
        db_rows = {}
        offset = 0
        while True:
            rows = (client.schema("screening").table("daily_market_data")
                    .select("stock_code,foreign_net_buy,inst_net_buy,close_price,change_rate,volume,trading_value")
                    .eq("trade_date", vd).range(offset, offset + 999).execute().data)
            db_rows.update({r["stock_code"]: r for r in rows})
            if len(rows) < 1000:
                break
            offset += 1000
        codes = [c for c in targets if c in db_rows][: (args.limit or 20)]
        token = get_access_token()
        limiter = RateLimiter(max_calls_per_sec=2)
        same = diff = 0
        for c in codes:
            made = build_rows(token, limiter, c, [vd.replace("-", "")])[vd.replace("-", "")]
            if not isinstance(made, dict):
                print(f"  {c}: 만들기 실패 — {made}")
                diff += 1
                continue
            keys = ["foreign_net_buy", "inst_net_buy", "close_price", "change_rate", "volume", "trading_value"]
            bad = [k for k in keys if (made[k] is None) != (db_rows[c][k] is None)
                   or (made[k] is not None and float(made[k]) != float(db_rows[c][k]))]
            if bad:
                diff += 1
                print(f"  {c}: 다름 {[(k, made[k], db_rows[c][k]) for k in bad]}")
            else:
                same += 1
        print(f"검증 결과({vd}): 일치 {same} / 불일치 {diff}")
        return

    dates = [d.replace("-", "") for d in args.dates]
    missing = {}
    for d in dates:
        have = existing_codes(client, f"{d[0:4]}-{d[4:6]}-{d[6:8]}")
        missing[d] = [c for c in targets if c not in have]
    need = sorted({c for lst in missing.values() for c in lst})
    for d in dates:
        logger.info(f"{d}: 수집 대상 {len(targets)}종목 중 빠진 종목 {len(missing[d])}개")
    if args.limit:
        need = need[: args.limit]
    logger.info(f"조회할 종목 {len(need)}개 (종목당 2회 호출, 초당 2건 → 약 {len(need) / 60:.0f}분)")

    token = get_access_token()
    limiter = RateLimiter(max_calls_per_sec=2)
    buffer, saved, skipped = [], {d: 0 for d in dates}, {d: {} for d in dates}

    for i, code in enumerate(need, 1):
        want = [d for d in dates if code in missing[d]]
        made = build_rows(token, limiter, code, want)
        for d, v in made.items():
            if isinstance(v, dict):
                buffer.append(v)
                saved[d] += 1
                if args.dry_run and i <= 5:
                    print("  [미리보기]", v)
            else:
                skipped[d][v] = skipped[d].get(v, 0) + 1
        if not args.dry_run and len(buffer) >= 50:
            save_rows(client, buffer)
            buffer = []
        if i % 200 == 0:
            logger.info(f"진행 {i}/{len(need)} — 만든 행 {saved}")
    if not args.dry_run and buffer:
        save_rows(client, buffer)

    mode = "저장 안 함(dry-run)" if args.dry_run else "저장 완료"
    for d in dates:
        logger.info(f"{d}: 만든 행 {saved[d]}개 ({mode}), 건너뜀 {sum(skipped[d].values())}개 {skipped[d]}")


if __name__ == "__main__":
    sys.exit(main())
