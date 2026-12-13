"""
screening/scripts/theme_common.py

주도 테마 탐지 공통 함수 (SCREENING-PATCH 024).
- 테마 사전(screening/theme_dictionary.json) 읽기
- ETF 구성종목으로 테마별 핵심/연관 종목 계산

KIS·Supabase를 부르지 않는 순수 계산만 둔다(PC에서 토큰 없이 시험할 수 있게).
계산 규칙의 근거는 비공개 문서 저장소 screening/theme_dictionary_draft.md 2장 ③·④.
"""

import json
import os

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
DICTIONARY_PATH = os.path.join(SCRIPT_DIR, "..", "theme_dictionary.json")

MANUAL_WEIGHT = 99.0   # 직접 고른 핵심 종목은 그 테마가 주 테마가 되도록 큰 값을 준다
OTHER_PRIMARY = "(본업)"  # 직접 고른 연관 종목의 주 테마 자리(어느 테마의 핵심도 아님)


def load_dictionary(path=DICTIONARY_PATH):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def dictionary_etf_codes(dictionary):
    """사전에 있는 모든 테마 ETF 코드 → 이름."""
    out = {}
    for t in dictionary["themes"]:
        for code, name in t["etfs"]:
            out[code] = name
    return out


def compute_membership(dictionary, holdings_by_etf, valid_codes=None):
    """
    테마별 소속 종목과 핵심/연관 역할을 계산한다.

    holdings_by_etf: {etf_code: [(stock_code, stock_name, weight_pct), ...]}
        구성종목을 받지 못한 ETF는 빠져 있어도 된다(그 테마의 ETF 수에서 빠짐).
    valid_codes: 주식 종목코드 집합(stock_master). 주면 그 밖의 코드(현금·선물 등)는 뺀다.

    반환: (members, warnings)
        members: [{theme, stock_code, stock_name, role, source, primary_theme,
                   avg_weight_pct, etf_count, theme_etf_total}, ...]
        warnings: 사람이 볼 경고 문장 목록
    """
    rule = dictionary["core_rule"]
    warnings = []
    theme_members = {}   # theme -> {code: dict}
    weights = {}         # code -> {theme: 평균 비중}  (주 테마 판정용)

    for t in dictionary["themes"]:
        name = t["name"]
        etfs = [code for code, _ in t["etfs"] if code in holdings_by_etf]
        n = len(etfs)
        if t["etfs"] and n < len(t["etfs"]):
            warnings.append(f"{name}: ETF {len(t['etfs'])}개 중 {n}개만 구성종목이 있음")
        agg = {}
        for e in etfs:
            for code, stock_name, w in holdings_by_etf[e]:
                if valid_codes is not None and code not in valid_codes:
                    continue
                a = agg.setdefault(code, [0, 0.0, 0.0, stock_name])
                a[0] += 1
                a[1] += float(w or 0)
                a[2] = max(a[2], float(w or 0))
        need = 1 if n <= rule["small_theme_max_etfs"] else max(rule["min_etfs"], round(n * rule["min_share"]))
        excluded = {code for code, _ in t["exclude"]}
        mem = {}
        for code, (k, s, mx, stock_name) in agg.items():
            avg = s / n
            is_member = (k >= need and avg >= rule["min_avg_weight"]) or (
                n <= rule["small_theme_max_etfs"] and mx >= rule["small_theme_min_weight"])
            if not is_member or code in excluded:
                continue
            mem[code] = dict(stock_code=code, stock_name=stock_name, source="etf",
                             avg_weight_pct=round(avg, 3), etf_count=k, theme_etf_total=n)
            weights.setdefault(code, {})[name] = avg
        for code, stock_name in t["manual_core"]:
            mem.setdefault(code, dict(stock_code=code, stock_name=stock_name, source="manual",
                                      avg_weight_pct=None, etf_count=0, theme_etf_total=n))
            weights.setdefault(code, {})[name] = MANUAL_WEIGHT
        for code, stock_name in t["manual_linked"]:
            mem.setdefault(code, dict(stock_code=code, stock_name=stock_name, source="manual",
                                      avg_weight_pct=None, etf_count=0, theme_etf_total=n))
            weights.setdefault(code, {})[OTHER_PRIMARY] = MANUAL_WEIGHT
        theme_members[name] = mem

    primary = {code: max(w, key=w.get) for code, w in weights.items() if w}
    for o in dictionary["primary_overrides"]:
        primary[o["code"]] = o["theme"]

    members = []
    for name, mem in theme_members.items():
        n_core = 0
        for code, m in mem.items():
            role = "core" if primary.get(code) == name else "linked"
            n_core += role == "core"
            members.append(dict(theme=name, role=role, primary_theme=primary.get(code), **m))
        if n_core < rule["min_core_warn"]:
            warnings.append(f"{name}: 핵심 종목이 {n_core}개뿐 (기준 {rule['min_core_warn']}개)")
    return members, warnings
