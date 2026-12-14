"""
screening/scripts/theme_lib.py

주도 테마 탐지 — 점수·순위·단계·3종목·수급 배지·동조성·묶음 계산 (SCREENING-PATCH 025).

KIS·Supabase를 부르지 않는 순수 계산만 둔다. 입력은 pandas 표이고, DB 읽기·쓰기는 run_theme_scoring.py가 한다.
계산 규칙은 비공개 문서 저장소의 되돌려 보기 스크립트 screening/theme_work/backtest2.py(2차 기준)를 옮긴 것이다.
확정 기준(theme_handoff.md 2장 "점수 기준"): ① 점수 3일 평균으로 순위, 새 진입/늦은 진입 ② 단계는 테마 10일 누적 초과만
③ (성과 잣대, 여기서는 쓰지 않음) ⑤ 그날 거래대금 10억 미만 종목 제외. ④ 재점화는 뺐다(참여 폭은 1차와 같은 2개 지표).
3종목·수급 배지·연관 종목 표시는 theme_dictionary_draft.md 6·7장.
"""

import numpy as np
import pandas as pd

# ---------------------------------------------------------------- 기준값
MIN_ROWS_PER_DAY = 1500   # 종목 수가 이보다 적은 날은 수집이 덜 된 날로 보고 뺀다
MKT_MIN_TV = 3e9          # 시장 평균 등락률은 거래대금 30억 이상 종목으로 계산
MIN_TV = 1e9              # ⑤ 그날 거래대금 10억 미만 종목은 그날 테마 계산에서 뺀다
FIRST_INDEX = 9           # 10거래일이 쌓여야 첫 점수
SYNC_DAYS = 15            # 동조성(연관 종목 가중치) 계산 기간
SYNC_MIN_OBS = 8          # 동조성을 계산할 최소 관측일
SYNC_DEFAULT = 0.5        # 관측일이 모자랄 때 연관 종목 가중치
UNIVERSE_SYNC = 0.5       # 3종목·수급 배지 대상: 핵심 + 동조성 0.5 이상 연관
PICK_MIN_TV5 = 3e9        # 3종목 대상: 5일 평균 거래대금 30억 이상
HOT_RET10 = 0.50          # 대장주 "많이 오름": 10일 상승률 50% 초과
STAGE_HOT, STAGE_SPREAD = 25.0, 10.0   # ② 단계: 테마 10일 누적 초과(%) 25 이상 과열, 10 이상 확산, 나머지 태동
TOP_N = 5                 # 새 진입: 오늘 상위 5, 직전 5거래일(있는 만큼) 동안 상위 5 밖
NEW_LOOKBACK = 5
WEIGHTS = dict(flow=0.30, breadth=0.25, rs=0.20, attn=0.15, diff=0.10)
BADGE_MIN_SIDE = 0.5      # 수급 배지: 외국인·기관 모두 |비율| 0.5% 미만이면 "주체없음"
BADGE_PAIR = 0.4          # 둘 다 순매수이고 작은 쪽이 큰 쪽의 40% 이상이면 "쌍끌이"
LABEL_MAIN, LABEL_GAP, LABEL_NONE = 0.5, 0.15, 0.3   # 연관 종목 표시(6장)
JOIN_LOOKBACK = 10        # "새로 합류": 10거래일 안에 0.3 미만 → 오늘 0.5 이상
BUNDLE_TOP = 10           # 묶음 테마: 구성 테마 순위를 이 순위 안에서 센다


def stage_of(ex10):
    if ex10 >= STAGE_HOT:
        return "과열"
    return "확산" if ex10 >= STAGE_SPREAD else "태동"


def flow_badge(f_ratio, i_ratio):
    """f_ratio, i_ratio: 순매수 ÷ 거래대금(%). 7장 배지 규칙."""
    if pd.isna(f_ratio) or pd.isna(i_ratio):
        return None
    if abs(f_ratio) < BADGE_MIN_SIDE and abs(i_ratio) < BADGE_MIN_SIDE:
        return "주체없음"
    if f_ratio > 0 and i_ratio > 0:
        if min(f_ratio, i_ratio) / max(f_ratio, i_ratio) >= BADGE_PAIR:
            return "쌍끌이"
        return "외국인주도" if f_ratio > i_ratio else "기관주도"
    if f_ratio < 0 and i_ratio < 0:
        return "동반매도"
    return "외국인주도" if f_ratio > i_ratio else "기관주도"


def _f(x, nd=4):
    """DB에 넣을 숫자: NaN·inf는 None."""
    if x is None:
        return None
    try:
        x = float(x)
    except (TypeError, ValueError):
        return None
    return None if not np.isfinite(x) else round(x, nd)


# ---------------------------------------------------------------- 패널
class Panel:
    """daily_market_data를 날짜×종목 표로 바꾼 것."""

    def __init__(self, dmd):
        dmd = dmd.copy()
        dmd["trade_date"] = dmd["trade_date"].astype(str)
        for c in ["close_price", "change_rate", "volume", "trading_value", "foreign_net_buy", "inst_net_buy"]:
            dmd[c] = pd.to_numeric(dmd[c], errors="coerce")
        n = dmd.groupby("trade_date").size()
        self.dropped_dates = sorted(n[n < MIN_ROWS_PER_DAY].index)
        dmd = dmd[dmd.trade_date.isin(n[n >= MIN_ROWS_PER_DAY].index)]
        P = {k: dmd.pivot(index="trade_date", columns="stock_code", values=k).sort_index()
             for k in ["close_price", "change_rate", "volume", "trading_value", "foreign_net_buy", "inst_net_buy"]}
        self.dates = P["close_price"].index.tolist()
        self.close, self.vol, self.tv = P["close_price"], P["volume"], P["trading_value"]
        self.mkt = P["change_rate"].where(self.tv >= MKT_MIN_TV).mean(axis=1)
        self.ex = P["change_rate"].sub(self.mkt, axis=0)          # 시장 대비 초과 등락률(%p)
        self.F = P["foreign_net_buy"].fillna(0)
        self.I = P["inst_net_buy"].fillna(0)
        self.net = self.F + self.I
        self.mkt_tv = self.tv.sum(axis=1)
        self.codes = set(self.close.columns)

    def sync(self, i, code, core):
        """종목 code의 15일 동조성: 시장 대비 초과 등락률과, 같은 테마 핵심 종목(자기 자신 제외) 평균의 상관.
        관측일이 모자라면 None."""
        others = [k for k in core if k != code and k in self.codes]
        if not others or code not in self.codes:
            return None
        lo = max(0, i - SYNC_DAYS + 1)
        cavg = self.ex.iloc[lo:i + 1][others].mean(axis=1)
        x = self.ex.iloc[lo:i + 1][code]
        ok = x.notna() & cavg.notna()
        if ok.sum() < SYNC_MIN_OBS:
            return None
        if x[ok].std() == 0 or cavg[ok].std() == 0:
            return 0.0
        return float(np.corrcoef(x[ok], cavg[ok])[0, 1])


# ---------------------------------------------------------------- 테마 소속
class Themes:
    """theme_members 행 목록 → 테마별 종목·역할·ETF 비중·이름."""

    def __init__(self, members, dictionary, panel):
        self.order = [t["name"] for t in dictionary["themes"]]
        self.group = {t["name"]: t.get("group") for t in dictionary["themes"]}
        self.us_pair = {t["name"]: t.get("us_pair") or [] for t in dictionary["themes"]}
        self.members, self.role, self.weight, self.source = {}, {}, {}, {}
        self.names = {}
        for m in members:
            t, c = m["theme"], m["stock_code"]
            self.names[c] = m.get("stock_name") or c
            if c not in panel.codes:
                continue
            self.members.setdefault(t, []).append(c)
            self.role.setdefault(t, {})[c] = m["role"]
            self.weight[(t, c)] = m.get("avg_weight_pct")
            self.source[(t, c)] = m.get("source")
        self.list = [t for t in self.order if self.members.get(t)]
        self.themes_of = {}
        for t in self.list:
            for c in self.members[t]:
                self.themes_of.setdefault(c, []).append(t)

    def core(self, t):
        return [c for c in self.members[t] if self.role[t][c] == "core"]


# ---------------------------------------------------------------- 점수
def _theme_metrics(P, TH, i, t):
    m, core = TH.members[t], TH.core(t)
    w = {}
    for c in m:
        if TH.role[t][c] == "core":
            w[c] = 1.0
            continue
        s = P.sync(i, c, core)
        w[c] = SYNC_DEFAULT if s is None else max(0.0, s)
    lw = [w[c] for c in m if TH.role[t][c] == "linked"]
    W = pd.Series(w)
    W = W[(P.tv.iloc[i][W.index] >= MIN_TV).values]    # ⑤
    if W.sum() == 0:
        return None

    def wavg(s):
        s = s.reindex(W.index)
        ok = s.notna()
        return float((s[ok] * W[ok]).sum() / W[ok].sum()) if W[ok].sum() > 0 else np.nan

    idx = W.index
    net5 = P.net.iloc[i - 4:i + 1][idx].sum()
    tv5 = P.tv.iloc[i - 4:i + 1][idx].sum()
    ma10 = P.close.iloc[i - 9:i + 1][idx].mean()
    vr = P.vol.iloc[i - 2:i + 1][idx].mean() / P.vol.iloc[i - 9:i - 2][idx].mean()
    ex5 = P.ex.iloc[i - 4:i + 1][idx].sum()
    ex10 = P.ex.iloc[i - 9:i + 1][idx].sum()
    share = P.tv.iloc[:i + 1][idx].mul(W, axis=1).sum(axis=1) / P.mkt_tv.iloc[:i + 1]
    return dict(flow_breadth=wavg((net5 > 0).astype(float)),
                flow_int=float((net5 * W).sum() / (tv5 * W).sum() * 100),
                above_ma=wavg((P.close.iloc[i][idx] > ma10).astype(float)),
                vol_surge=wavg((vr >= 1.5).astype(float)),
                ex5=wavg(ex5), ex10=wavg(ex10),
                attn=float(share.iloc[-3:].mean() / share.iloc[-10:-3].mean()),
                linked_w=float(np.mean(lw)) if lw else np.nan,
                n_members=len(m), n_used=int(len(W)))


def score_all(P, TH):
    """계산할 수 있는 모든 날(10번째 거래일부터)의 테마 점수·3일 평균·순위·단계·새 진입. 날짜·테마별 1행."""
    rows = []
    for i in range(FIRST_INDEX, len(P.dates)):
        for t in TH.list:
            r = _theme_metrics(P, TH, i, t)
            if r:
                rows.append(dict(date=P.dates[i], i=i, theme=t, **r))
    R = pd.DataFrame(rows).sort_values(["theme", "date"]).reset_index(drop=True)
    R["accel"] = R.ex5 - R.ex10 / 2
    R["linked_chg"] = R.groupby("theme").linked_w.diff(5)

    def pct(col):
        return R.groupby("date")[col].rank(pct=True)

    R["s_flow"] = (pct("flow_breadth") + pct("flow_int")) / 2
    R["s_breadth"] = (pct("above_ma") + pct("vol_surge")) / 2
    R["s_rs"] = (pct("ex5") + pct("accel")) / 2
    R["s_attn"] = pct("attn")
    R["s_diff"] = pct("linked_chg").fillna(0.5)
    R["score"] = 100 * (WEIGHTS["flow"] * R.s_flow + WEIGHTS["breadth"] * R.s_breadth + WEIGHTS["rs"] * R.s_rs
                        + WEIGHTS["attn"] * R.s_attn + WEIGHTS["diff"] * R.s_diff)
    R["score3"] = R.groupby("theme").score.transform(lambda s: s.rolling(3, min_periods=1).mean())
    R["rank"] = R.groupby("date").score3.rank(ascending=False, method="min").astype(int)
    R["stage"] = R.ex10.map(stage_of)
    R["ex10_rel"] = R.ex10 - R.groupby("date").ex10.transform("mean")

    out = []
    for _, g in R.groupby("theme"):
        g = g.sort_values("date").copy()
        rk = g["rank"].tolist()
        g["rank_prev"] = [rk[j - 1] if j > 0 else None for j in range(len(rk))]
        new = []
        for j in range(len(rk)):
            prev = rk[max(0, j - NEW_LOOKBACK):j]
            new.append(rk[j] <= TOP_N and len(prev) > 0 and all(x > TOP_N for x in prev))
        g["new_entry"] = new
        out.append(g)
    R = pd.concat(out).sort_values(["date", "rank", "theme"]).reset_index(drop=True)
    R["entry_flag"] = [("late" if st == "과열" else "new") if ne else None for ne, st in zip(R.new_entry, R.stage)]
    return R


# ---------------------------------------------------------------- 3종목·수급
def universe(P, TH, i, t):
    """3종목·수급 배지 대상: 핵심 + 15일 동조성 0.5 이상 연관."""
    core = TH.core(t)
    u = []
    for c in TH.members[t]:
        if TH.role[t][c] == "core":
            u.append(c)
            continue
        s = P.sync(i, c, core)
        if s is not None and s >= UNIVERSE_SYNC:
            u.append(c)
    return u


def theme_flow(P, TH, i, t):
    """테마 대상 종목의 그날 외국인·기관 순매수·거래대금 합(원)과, 5일 동일가중 비율(%)·배지."""
    u = universe(P, TH, i, t)
    if not u:
        return dict(n_universe=0)
    tvs = P.tv.iloc[i - 4:i + 1][u].sum()
    okc = tvs[tvs > 0].index
    fr = float((P.F.iloc[i - 4:i + 1][okc].sum() / tvs[okc]).mean() * 100) if len(okc) else np.nan
    ir = float((P.I.iloc[i - 4:i + 1][okc].sum() / tvs[okc]).mean() * 100) if len(okc) else np.nan
    return dict(n_universe=len(u),
                f_net=float(P.F.iloc[i][u].sum()), i_net=float(P.I.iloc[i][u].sum()),
                tv_sum=float(P.tv.iloc[i][u].fillna(0).sum()),
                f_ratio5=fr, i_ratio5=ir, flow_badge=flow_badge(fr, ir))


def theme_picks(P, TH, i, t, sync_label=None):
    """대표·대장·수급주도 3종목(6장). 겹치면 대표 → 대장 → 수급 순서로 다음 순위."""
    u = universe(P, TH, i, t)
    tv5avg = P.tv.iloc[i - 4:i + 1][u].mean()
    u = [c for c in u if tv5avg.get(c, 0) >= PICK_MIN_TV5]
    if not u:
        return []
    f = pd.DataFrame(index=u)
    f["ex5"] = P.ex.iloc[i - 4:i + 1][u].sum()
    f["ret10"] = P.close.iloc[i][u] / P.close.iloc[i - 9][u] - 1
    f["tv20"] = P.tv.iloc[max(0, i - 19):i + 1][u].mean()
    f["f5"] = P.F.iloc[i - 4:i + 1][u].sum()
    f["i5"] = P.I.iloc[i - 4:i + 1][u].sum()
    f["tv5"] = P.tv.iloc[i - 4:i + 1][u].sum()
    f["net5"] = f.f5 + f.i5
    f["ratio"] = f.net5 / f.tv5
    f["wt"] = [TH.weight.get((t, c)) for c in u]
    f["core"] = [TH.role[t][c] == "core" for c in u]

    taken, picks = set(), []

    def take(role, order):
        for c in order:
            if c not in taken:
                taken.add(c)
                picks.append((role, c))
                return

    core = f[f.core]
    if len(core):
        wt = pd.to_numeric(core.wt, errors="coerce")
        order = wt.dropna().sort_values(ascending=False).index.tolist() if wt.notna().any() \
            else core.tv20.sort_values(ascending=False).index.tolist()
        take("rep", order)
    take("leader", f.ex5.sort_values(ascending=False).index.tolist())
    take("flow", f[f.net5 > 0].ratio.sort_values(ascending=False).index.tolist())

    out = []
    for rank, (role, c) in enumerate(picks, 1):
        r = f.loc[c]
        fr, ir = (r.f5 / r.tv5 * 100, r.i5 / r.tv5 * 100) if r.tv5 > 0 else (np.nan, np.nan)
        out.append(dict(pick_role=role, stock_code=c, stock_name=TH.names.get(c, c),
                        member_role=TH.role[t][c], ex5=_f(r.ex5), ret10=_f(r.ret10 * 100),
                        hot=bool(role == "leader" and r.ret10 > HOT_RET10),
                        f_net5=_f(r.f5, 0), i_net5=_f(r.i5, 0), tv5=_f(r.tv5, 0),
                        flow_ratio5=_f(r.ratio * 100), stock_badge=flow_badge(fr, ir),
                        avg_weight_pct=_f(r.wt), sync_label=(sync_label or {}).get(c)))
    return out


# ---------------------------------------------------------------- 연관 종목 동조성
def stock_sync(P, TH, i):
    """연관 종목(어느 테마에서든 연관인 종목)마다, 속한 테마 각각과의 15일 동조성과 표시(6장).
    반환: (rows, label_by_code)"""
    linked = sorted({c for t in TH.list for c in TH.members[t] if TH.role[t][c] == "linked"})
    rows, label_by_code = [], {}
    for c in linked:
        cur = {}
        for t in TH.themes_of.get(c, []):
            cur[t] = P.sync(i, c, TH.core(t))
        vals = sorted(((s, t) for t, s in cur.items() if s is not None), reverse=True)
        if not vals:
            label = "계산 불가"
        elif all(s < LABEL_NONE for s, _ in vals):
            label = "개별 움직임"
        elif vals[0][0] >= LABEL_MAIN and (len(vals) == 1 or vals[0][0] - vals[1][0] >= LABEL_GAP):
            label = f"{vals[0][1]} 재료 ({vals[0][0]:.2f})"
        else:
            label = "혼재 (" + " · ".join(f"{t} {s:.2f}" for s, t in vals[:2]) + ")"
        label_by_code[c] = label
        for t, s in cur.items():
            joined = False
            if TH.role[t][c] == "linked" and s is not None and s >= LABEL_MAIN:   # 핵심 종목에는 "새로 합류"를 쓰지 않음
                past = [P.sync(j, c, TH.core(t)) for j in range(max(0, i - JOIN_LOOKBACK), i)]
                joined = any(p is not None and p < LABEL_NONE for p in past)
            rows.append(dict(theme=t, stock_code=c, stock_name=TH.names.get(c, c), member_role=TH.role[t][c],
                             sync_15d=_f(s), newly_joined=joined, stock_label=label))
    return rows, label_by_code


# ---------------------------------------------------------------- 묶음 테마
def bundle_states(Rd, dictionary, rule):
    """Rd: 하루치 score_all 결과. rule(필수 테마 순위 목록, 선택 테마 순위 목록) → 켜짐 여부."""
    rank = {t: int(r) for t, r in zip(Rd.theme, Rd["rank"])}
    out = []
    for b in dictionary["bundles"]:
        req = {t: rank.get(t) for t in b["themes"]}
        opt = {t: rank.get(t) for t in b.get("optional", [])}
        n_hit = sum(1 for r in req.values() if r is not None and r <= BUNDLE_TOP)
        n_opt = sum(1 for r in opt.values() if r is not None and r <= BUNDLE_TOP)
        out.append(dict(bundle=b["name"], ranks={**req, **opt}, n_required=len(req), n_hit=n_hit, n_optional_hit=n_opt,
                        is_on=bool(rule(list(req.values()), list(opt.values())))))
    return out


# ---------------------------------------------------------------- 미국 짝 (사실만, 점수에 안 넣음)
def us_facts(us, TH, date, benchmark="SPY"):
    """date(KST 계산일)보다 앞선 미국 거래일만 쓴다(그날 미국 행은 장 시작 전 값, 2026-12-14 확인).
    반환: {theme: dict(us_pair, us_asof, us_ret1, us_ret5, us_rel5)}"""
    if us is None or us.empty:
        return {}
    u = us[us.trade_date.astype(str) < date]
    if u.empty:
        return {}
    px = u.pivot(index="trade_date", columns="symbol", values="close_price").sort_index().astype(float)

    def ret(sym, n):
        s = px[sym].dropna() if sym in px else pd.Series(dtype=float)
        return (s.iloc[-1] / s.iloc[-1 - n] - 1) * 100 if len(s) > n else np.nan

    spy5 = ret(benchmark, 5)
    out = {}
    for t in TH.list:
        pair = TH.us_pair.get(t) or []
        if not pair:
            continue
        r1 = np.nanmean([ret(s, 1) for s in pair]) if pair else np.nan
        r5 = np.nanmean([ret(s, 5) for s in pair]) if pair else np.nan
        asof = max((str(px[s].dropna().index[-1]) for s in pair if s in px and px[s].notna().any()), default=None)
        out[t] = dict(us_pair=",".join(pair), us_asof=asof, us_ret1=_f(r1, 2), us_ret5=_f(r5, 2), us_rel5=_f(r5 - spy5, 2))
    return out
