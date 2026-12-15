// SCREENING-PATCH 027: /screening 세 번째 탭 "주도 테마"
// 정기 실행의 run_theme_scoring.py(SCREENING-PATCH 025)가 저장한 표를 읽기만 한다.
//   theme_daily(테마별 하루 결과), theme_daily_picks(3종목), theme_bundle_daily(묶음),
//   theme_stock_sync(연관 종목 동조성), theme_member_changes·etf_list(이번 주 바뀐 것)
// 설계: docs/screening/theme_dictionary_draft.md 7장
import { useEffect, useMemo, useState } from 'react'
import {
  LineChart, Line, BarChart, Bar, XAxis, YAxis, Tooltip, Legend, ReferenceLine, ResponsiveContainer,
} from 'recharts'
import { supabaseScreening } from '../lib/supabaseScreening'
// 묶음 테마의 필수/선택 구분은 DB에 없어 테마 사전에서 읽는다(비밀값 없음, 공개 저장소 파일)
import { bundles as BUNDLE_DEFS } from '../../screening/theme_dictionary.json'

const TOP_N = 10
const HISTORY_DAYS = 20
const ROLE_ORDER = ['rep', 'leader', 'flow']
const ROLE_KO = { rep: '대표', leader: '대장', flow: '수급주도' }
const ROLE_DESC = {
  rep: 'ETF 평균 비중 1위',
  leader: '5일 시장 대비 초과 1위',
  flow: '5일 외국인+기관 순매수 ÷ 거래대금 1위',
}
// 두 계열(외국인·기관) 색: 검증한 범주 색 1·2번(색약 구분 통과). 주황은 흰 바탕 대비가 낮아 범례·숫자를 함께 보여 준다.
const COLOR_F = '#257de0'
const COLOR_I = '#f47230'
const STAGE_STYLE = {
  태동: { background: '#e0f2fe', color: '#075985' },
  확산: { background: '#fef3c7', color: '#92400e' },
  과열: { background: '#fee2e2', color: '#991b1b' },
}

// ---------------------------------------------------------------- 숫자 표시
function toNum(v) {
  if (v === null || v === undefined || v === '') return null
  const n = Number(v)
  return Number.isNaN(n) ? null : n
}

function signed(v, digits = 1, unit = '%') {
  const n = toNum(v)
  if (n === null) return '-'
  const fixed = n.toFixed(digits)
  if (Number(fixed) === 0) return `${(0).toFixed(digits)}${unit}`
  return `${Number(fixed) > 0 ? '+' : ''}${fixed}${unit}`
}

// 원 → 억 원 (부호 포함)
function eok(v) {
  const n = toNum(v)
  if (n === null) return '-'
  const x = n / 100000000
  const s = Math.abs(x) >= 100 ? x.toFixed(0) : x.toFixed(1)
  return `${x > 0 ? '+' : ''}${s}억`
}

// 한국 방식: 양수 빨강, 음수 파랑
function upDownColor(v) {
  const n = toNum(v)
  if (n === null) return undefined
  if (Number(n.toFixed(1)) > 0) return '#dc2626'
  if (Number(n.toFixed(1)) < 0) return '#2563eb'
  return undefined
}

const mmdd = (iso) => (iso ? `${iso.slice(5, 7)}-${iso.slice(8, 10)}` : '-')

function addDays(iso, n) {
  const d = new Date(`${iso}T00:00:00Z`)
  d.setUTCDate(d.getUTCDate() + n)
  return d.toISOString().slice(0, 10)
}

// ---------------------------------------------------------------- 데이터 읽기
function useThemeData() {
  const [dates, setDates] = useState([])
  const [selectedDate, setSelectedDate] = useState(null)
  const [data, setData] = useState(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState(null)

  useEffect(() => {
    async function fetchDates() {
      // 하루 28행이라 1위 행만 읽어 날짜 목록을 만든다(1,000행 제한 안쪽으로 몇 년치)
      const { data: rows, error: e } = await supabaseScreening
        .from('theme_daily')
        .select('trade_date')
        .eq('rank', 1)
        .order('trade_date', { ascending: false })
        .limit(1000)
      if (e) {
        setError(e.message)
        setLoading(false)
        return
      }
      const list = [...new Set(rows.map((r) => r.trade_date))]
      setDates(list)
      if (list.length > 0) setSelectedDate(list[0])
      else setLoading(false)
    }
    fetchDates()
  }, [])

  useEffect(() => {
    if (!selectedDate) return
    async function fetchDay() {
      setLoading(true)
      setError(null)
      const idx = dates.indexOf(selectedDate)
      const from = dates[Math.min(idx + HISTORY_DAYS - 1, dates.length - 1)]
      const weekAgo = addDays(selectedDate, -7)
      const q = (t) => supabaseScreening.from(t)
      const results = await Promise.all([
        q('theme_daily').select('*').eq('trade_date', selectedDate).order('rank'),
        q('theme_daily')
          .select('trade_date, theme, rank, f_net, i_net, tv_sum')
          .gte('trade_date', from)
          .lte('trade_date', selectedDate)
          .order('trade_date')
          .limit(1000),
        q('theme_daily_picks').select('*').eq('trade_date', selectedDate),
        q('theme_bundle_daily').select('*').eq('trade_date', selectedDate),
        q('theme_stock_sync').select('*').eq('trade_date', selectedDate).eq('member_role', 'linked'),
        q('theme_member_changes').select('*').gt('changed_on', weekAgo).lte('changed_on', selectedDate)
          .order('changed_on', { ascending: false }).limit(200),
        q('etf_list').select('etf_code, etf_name, first_seen').eq('theme_candidate', true)
          .gt('first_seen', weekAgo).lte('first_seen', selectedDate),
        // 수집을 처음 시작한 날(2026-12-14)에는 모든 ETF가 '처음 본' ETF라 후보 알림에서 뺀다(수집 스크립트와 같은 규칙)
        q('etf_list').select('first_seen').order('first_seen').limit(1),
      ])
      const failed = results.find((r) => r.error)
      if (failed) {
        setError(failed.error.message)
        setLoading(false)
        return
      }
      const [daily, hist, picks, bundles, sync, changes, etfs, firstRun] = results.map((r) => r.data || [])
      const firstDay = firstRun[0]?.first_seen
      const newEtfs = etfs.filter((e) => e.first_seen !== firstDay)
      setData({ daily, hist, picks, bundles, sync, changes, newEtfs })
      setLoading(false)
    }
    fetchDay()
  }, [dates, selectedDate])

  return { dates, selectedDate, setSelectedDate, data, loading, error }
}

// ---------------------------------------------------------------- 작은 조각
function Chip({ children, style }) {
  return (
    <span style={{ display: 'inline-block', padding: '1px 8px', borderRadius: 10, fontSize: 12,
      background: '#f1f5f9', color: '#334155', whiteSpace: 'nowrap', ...style }}>
      {children}
    </span>
  )
}

function StageChip({ stage }) {
  return <Chip style={STAGE_STYLE[stage]}>{stage || '-'}</Chip>
}

function RankChange({ rank, prev }) {
  if (prev === null || prev === undefined) return <span style={{ fontSize: 12, color: '#64748b' }}> 새</span>
  const d = prev - rank
  if (d === 0) return <span style={{ fontSize: 12, color: '#94a3b8' }}> -</span>
  return (
    <span style={{ fontSize: 12, color: d > 0 ? '#dc2626' : '#2563eb' }}>
      {' '}{d > 0 ? '▲' : '▼'}{Math.abs(d)}
    </span>
  )
}

function UsPair({ row }) {
  if (!row.us_pair) return <span style={{ color: '#94a3b8' }}>짝 없음</span>
  return (
    <span>
      {row.us_pair.split(',').join('·')}{' '}
      <span style={{ color: upDownColor(row.us_ret5) }}>5일 {signed(row.us_ret5)}</span>
      <span style={{ fontSize: 12, color: '#64748b' }}> (SPY 대비 {signed(row.us_rel5, 1, '%p')}, {mmdd(row.us_asof)} 마감)</span>
    </span>
  )
}

// ---------------------------------------------------------------- 알림 띠
function AlertStrip({ daily, bundles }) {
  const fresh = daily.filter((r) => r.entry_flag === 'new')
  const late = daily.filter((r) => r.entry_flag && r.entry_flag !== 'new')
  const on = bundles.filter((b) => b.is_on)
  if (fresh.length + late.length + on.length === 0) {
    return <div style={{ ...stripStyle, background: '#f8fafc', color: '#64748b' }}>오늘 새 진입·켜진 묶음 테마 없음</div>
  }
  return (
    <div style={{ ...stripStyle, background: '#fffbeb' }}>
      {fresh.length > 0 && (
        <div>🔔 <b>새 진입</b>: {fresh.map((r) => `${r.theme}(${r.rank}위·${r.stage})`).join(', ')}</div>
      )}
      {late.length > 0 && (
        <div style={{ color: '#b45309' }}>⚠ <b>늦은 진입(주의, 과열 단계)</b>: {late.map((r) => `${r.theme}(${r.rank}위)`).join(', ')}</div>
      )}
      {on.length > 0 && (
        <div>🧩 <b>켜진 묶음 테마</b>: {on.map((b) => `${b.bundle}(${b.n_hit}/${b.n_required})`).join(', ')}</div>
      )}
    </div>
  )
}

// ---------------------------------------------------------------- 테마 펼침: 3종목
function PickCard({ role, pick }) {
  return (
    <div style={cardStyle}>
      <div style={{ fontSize: 12, color: '#64748b' }}>{ROLE_KO[role]} · {ROLE_DESC[role]}</div>
      {!pick ? (
        <div style={{ marginTop: 8, color: '#94a3b8' }}>
          해당 없음{role === 'flow' ? ' (5일 순매수가 플러스인 종목 없음)' : ''}
        </div>
      ) : (
        <>
          <div style={{ marginTop: 4, fontWeight: 700, fontSize: 15 }}>
            {pick.stock_name} <span style={{ fontWeight: 400, fontSize: 12, color: '#94a3b8' }}>{pick.stock_code}</span>
          </div>
          <div style={{ marginTop: 4, display: 'flex', gap: 4, flexWrap: 'wrap' }}>
            <Chip>{pick.member_role === 'core' ? '핵심' : '연관'}</Chip>
            {pick.hot && <Chip style={STAGE_STYLE.과열}>많이 오름</Chip>}
            {pick.stock_badge && <Chip>{pick.stock_badge}</Chip>}
          </div>
          {pick.sync_label && <div style={{ marginTop: 4, fontSize: 12, color: '#475569' }}>{pick.sync_label}</div>}
          <div style={{ marginTop: 6, fontSize: 13, lineHeight: 1.6 }}>
            5일 시장 대비 <span style={{ color: upDownColor(pick.ex5) }}>{signed(pick.ex5)}</span>
            {' · '}10일 <span style={{ color: upDownColor(pick.ret10) }}>{signed(pick.ret10)}</span>
            <br />
            외국인 5일 {eok(pick.f_net5)} · 기관 5일 {eok(pick.i_net5)}
            <br />
            순매수 ÷ 거래대금 {signed(pick.flow_ratio5)}
            {pick.avg_weight_pct !== null && pick.avg_weight_pct !== undefined && (
              <> · ETF 평균 비중 {toNum(pick.avg_weight_pct).toFixed(1)}%</>
            )}
          </div>
        </>
      )}
    </div>
  )
}

// ---------------------------------------------------------------- 테마 펼침: 순위 흐름
function RankFlow({ rows, nThemes }) {
  const data = rows.map((r) => ({ date: mmdd(r.trade_date), rank: r.rank }))
  return (
    <div>
      <div style={subTitle}>최근 {data.length}거래일 순위 흐름 (위쪽이 1위)</div>
      <ResponsiveContainer width="100%" height={180}>
        <LineChart data={data} margin={{ top: 8, right: 12, left: 0, bottom: 0 }}>
          <XAxis dataKey="date" tick={axisTick} axisLine={{ stroke: '#e2e8f0' }} tickLine={false} />
          <YAxis reversed domain={[1, nThemes]} ticks={[1, 5, 10, 15, 20, nThemes]} allowDecimals={false}
            tick={axisTick} width={28} axisLine={false} tickLine={false} />
          <ReferenceLine y={TOP_N} stroke="#cbd5e1" strokeDasharray="4 4" />
          <Tooltip formatter={(v) => [`${v}위`, '순위']} contentStyle={tooltipStyle} />
          <Line type="monotone" dataKey="rank" stroke={COLOR_F} strokeWidth={2} dot={{ r: 3, fill: COLOR_F }} activeDot={{ r: 5 }} />
        </LineChart>
      </ResponsiveContainer>
    </div>
  )
}

// ---------------------------------------------------------------- 테마 펼침: 수급 흐름
function streak(rows, key) {
  // 가장 최근 날부터 거꾸로 순매수(> 0)가 이어진 날 수
  let n = 0
  for (let k = rows.length - 1; k >= 0; k--) {
    if ((toNum(rows[k][key]) ?? 0) > 0) n++
    else break
  }
  return n
}

function FlowSection({ rows }) {
  const [period, setPeriod] = useState(5)
  const part = rows.slice(-period)
  const sum = (key) => part.reduce((a, r) => a + (toNum(r[key]) ?? 0), 0)
  const fSum = sum('f_net')
  const iSum = sum('i_net')
  const tvSum = sum('tv_sum')
  const data = part.reduce((acc, r) => {
    const f = (toNum(r.f_net) ?? 0) / 1e8
    const i = (toNum(r.i_net) ?? 0) / 1e8
    const prev = acc[acc.length - 1]
    return [...acc, { date: mmdd(r.trade_date), f, i, fc: (prev?.fc ?? 0) + f, ic: (prev?.ic ?? 0) + i }]
  }, [])
  const eokTick = (v) => `${Math.round(v)}억`
  const eokTip = (v) => `${v > 0 ? '+' : ''}${v.toFixed(1)}억`

  return (
    <div>
      <div style={{ ...subTitle, display: 'flex', alignItems: 'center', gap: 8 }}>
        수급 흐름
        {[5, 10, 20].map((p) => (
          <button key={p} onClick={() => setPeriod(p)} style={smallBtn(period === p)}>{p}일</button>
        ))}
        {rows.length < period && <span style={{ fontSize: 12, color: '#94a3b8' }}>(쌓인 {rows.length}일만)</span>}
      </div>
      <div style={{ fontSize: 13, lineHeight: 1.7, marginBottom: 6 }}>
        <span style={{ color: COLOR_F }}>■</span> 외국인 {eok(fSum)}
        {tvSum > 0 && <> (거래대금 대비 {signed((fSum / tvSum) * 100, 2)})</>} · 연속 순매수 {streak(rows, 'f_net')}일
        <br />
        <span style={{ color: COLOR_I }}>■</span> 기관 {eok(iSum)}
        {tvSum > 0 && <> (거래대금 대비 {signed((iSum / tvSum) * 100, 2)})</>} · 연속 순매수 {streak(rows, 'i_net')}일
      </div>
      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(260px, 1fr))', gap: 12 }}>
        <div>
          <div style={chartCaption}>하루 순매수 (억 원)</div>
          <ResponsiveContainer width="100%" height={170}>
            <BarChart data={data} margin={{ top: 8, right: 8, left: 0, bottom: 0 }} barGap={2}>
              <XAxis dataKey="date" tick={axisTick} axisLine={{ stroke: '#e2e8f0' }} tickLine={false} />
              <YAxis tickFormatter={eokTick} tick={axisTick} width={48} axisLine={false} tickLine={false} />
              <ReferenceLine y={0} stroke="#94a3b8" />
              <Tooltip formatter={(v, name) => [eokTip(v), name]} contentStyle={tooltipStyle} />
              <Legend wrapperStyle={{ fontSize: 12 }} itemSorter="dataKey" />
              <Bar dataKey="f" name="외국인" fill={COLOR_F} radius={[2, 2, 0, 0]} />
              <Bar dataKey="i" name="기관" fill={COLOR_I} radius={[2, 2, 0, 0]} />
            </BarChart>
          </ResponsiveContainer>
        </div>
        <div>
          <div style={chartCaption}>누적 순매수 (억 원, {data.length}일 첫날부터)</div>
          <ResponsiveContainer width="100%" height={170}>
            <LineChart data={data} margin={{ top: 8, right: 8, left: 0, bottom: 0 }}>
              <XAxis dataKey="date" tick={axisTick} axisLine={{ stroke: '#e2e8f0' }} tickLine={false} />
              <YAxis tickFormatter={eokTick} tick={axisTick} width={48} axisLine={false} tickLine={false} />
              <ReferenceLine y={0} stroke="#94a3b8" />
              <Tooltip formatter={(v, name) => [eokTip(v), name]} contentStyle={tooltipStyle} />
              <Legend wrapperStyle={{ fontSize: 12 }} itemSorter="dataKey" />
              <Line type="monotone" dataKey="fc" name="외국인" stroke={COLOR_F} strokeWidth={2} dot={{ r: 3, fill: COLOR_F }} />
              <Line type="monotone" dataKey="ic" name="기관" stroke={COLOR_I} strokeWidth={2} dot={{ r: 3, fill: COLOR_I }} />
            </LineChart>
          </ResponsiveContainer>
        </div>
      </div>
      <p style={noteStyle}>
        흐름은 테마 대상 종목의 금액 합이라 큰 종목 영향이 큽니다. 순위표의 수급 배지는 종목별 비율의 평균(동일가중)이라 서로 다를 수 있습니다.
      </p>
    </div>
  )
}

// ---------------------------------------------------------------- 테마 펼침: 연관 종목
function LinkedStocks({ rows }) {
  if (rows.length === 0) return <div style={{ color: '#94a3b8', fontSize: 13 }}>연관 종목 없음</div>
  const sorted = [...rows].sort((a, b) => (toNum(b.sync_15d) ?? -9) - (toNum(a.sync_15d) ?? -9))
  return (
    <div style={{ overflowX: 'auto' }}>
      <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 13 }}>
        <thead>
          <tr>
            <th style={cellStyle}>종목</th>
            <th style={cellStyle}>15일 동조성</th>
            <th style={cellStyle}>움직임</th>
          </tr>
        </thead>
        <tbody>
          {sorted.map((r) => (
            <tr key={r.stock_code}>
              <td style={cellStyle}>
                {r.stock_name}{' '}
                {r.newly_joined && <Chip style={{ background: '#dcfce7', color: '#166534' }}>새로 합류</Chip>}
              </td>
              <td style={cellStyle}>{toNum(r.sync_15d) === null ? '-' : toNum(r.sync_15d).toFixed(2)}</td>
              <td style={cellStyle}>{r.stock_label || '-'}</td>
            </tr>
          ))}
        </tbody>
      </table>
      <p style={noteStyle}>동조성 = 최근 15일 이 종목과 테마 핵심 종목의 시장 대비 초과 등락률 상관. 0.5 이상이면 3종목 후보에 들어갑니다.</p>
    </div>
  )
}

function ThemeDetail({ theme, picks, hist, sync, nThemes }) {
  const byRole = Object.fromEntries(picks.map((p) => [p.pick_role, p]))
  return (
    <div style={{ padding: '12px 4px 16px', display: 'grid', gap: 18 }}>
      <div>
        <div style={subTitle}>{theme} 3종목</div>
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(220px, 1fr))', gap: 10 }}>
          {ROLE_ORDER.map((role) => <PickCard key={role} role={role} pick={byRole[role]} />)}
        </div>
      </div>
      <RankFlow rows={hist} nThemes={nThemes} />
      <FlowSection rows={hist} />
      <div>
        <div style={subTitle}>연관 종목 동조성</div>
        <LinkedStocks rows={sync} />
      </div>
    </div>
  )
}

// ---------------------------------------------------------------- 맨 아래: 묶음 테마, 이번 주 바뀐 것
function BundleTable({ bundles }) {
  const byName = Object.fromEntries(bundles.map((b) => [b.bundle, b]))
  const rankText = (ranks, t) => {
    const r = ranks?.[t]
    return r === null || r === undefined ? `${t} -` : `${t} ${r}위${r <= TOP_N ? ' ✓' : ''}`
  }
  return (
    <div style={{ overflowX: 'auto' }}>
      <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 13 }}>
        <thead>
          <tr>
            <th style={cellStyle}>묶음</th>
            <th style={cellStyle}>상태</th>
            <th style={cellStyle}>필수 구성 테마 (상위 {TOP_N}위 안 ✓)</th>
            <th style={cellStyle}>선택(표시만)</th>
          </tr>
        </thead>
        <tbody>
          {BUNDLE_DEFS.map((def) => {
            const b = byName[def.name]
            return (
              <tr key={def.name}>
                <td style={cellStyle}>{def.name}</td>
                <td style={cellStyle}>
                  {!b ? '-' : b.is_on
                    ? <Chip style={{ background: '#dcfce7', color: '#166534' }}>켜짐 {b.n_hit}/{b.n_required}</Chip>
                    : <Chip>꺼짐 {b.n_hit}/{b.n_required}</Chip>}
                </td>
                <td style={cellStyle}>{def.themes.map((t) => rankText(b?.ranks, t)).join(' · ')}</td>
                <td style={cellStyle}>{def.optional.length ? def.optional.map((t) => rankText(b?.ranks, t)).join(' · ') : '-'}</td>
              </tr>
            )
          })}
        </tbody>
      </table>
      <p style={noteStyle}>켜짐 기준: 필수 구성 테마의 과반(2개 중 2, 3개 중 2, 4개 중 3)이 상위 {TOP_N}위 안.</p>
    </div>
  )
}

function WeeklyChanges({ changes, newEtfs }) {
  if (changes.length === 0 && newEtfs.length === 0) {
    return <div style={{ fontSize: 13, color: '#94a3b8' }}>최근 7일 동안 바뀐 것 없음</div>
  }
  return (
    <div style={{ fontSize: 13, lineHeight: 1.7 }}>
      {newEtfs.length > 0 && (
        <div>
          <b>새 테마 ETF 후보</b> (사전 추가 여부는 사람이 판단):{' '}
          {newEtfs.map((e) => `${e.etf_name}(${e.etf_code}, ${mmdd(e.first_seen)})`).join(', ')}
        </div>
      )}
      {changes.length > 0 && (
        <div>
          <b>테마 소속 변화</b> {changes.length}건
          <ul style={{ margin: '4px 0 0', paddingLeft: 18 }}>
            {changes.map((c) => (
              <li key={c.id}>
                {mmdd(c.changed_on)} {c.theme} · {c.stock_name || c.stock_code} · {c.change_type}
                {(c.before_value || c.after_value) && ` (${c.before_value ?? '-'} → ${c.after_value ?? '-'})`}
              </li>
            ))}
          </ul>
        </div>
      )}
    </div>
  )
}

// ---------------------------------------------------------------- 탭 본체
export default function ScreeningThemes() {
  const { dates, selectedDate, setSelectedDate, data, loading, error } = useThemeData()
  const [openTheme, setOpenTheme] = useState(null)
  const [showAll, setShowAll] = useState(false)

  const histByTheme = useMemo(() => {
    const m = {}
    for (const r of data?.hist || []) (m[r.theme] ||= []).push(r)
    return m
  }, [data])

  if (loading) return <div style={{ padding: 24 }}>불러오는 중...</div>
  if (error) return <div style={{ padding: 24, color: 'red' }}>에러: {error}</div>
  if (!data || dates.length === 0) return <p>아직 주도 테마 결과가 없습니다.</p>

  const { daily, picks, bundles, sync, changes, newEtfs } = data
  const rows = showAll ? daily : daily.slice(0, TOP_N)
  const nThemes = daily.length || 28

  return (
    <div>
      <div style={{ display: 'flex', alignItems: 'center', gap: 12, flexWrap: 'wrap', marginBottom: 8 }}>
        <select value={selectedDate || ''} onChange={(e) => { setSelectedDate(e.target.value); setOpenTheme(null) }}
          style={{ padding: 8 }}>
          {dates.map((d) => <option key={d} value={d}>{d}</option>)}
        </select>
        <span style={{ fontSize: 12, color: '#64748b' }}>
          한국 16:15 기준 · 미국은 전날 마감 · 당일 수급은 잠정치
        </span>
      </div>

      <AlertStrip daily={daily} bundles={bundles} />

      <div style={{ overflowX: 'auto' }}>
        <table style={{ width: '100%', borderCollapse: 'collapse' }}>
          <thead>
            <tr>
              <th style={cellStyle}>순위</th>
              <th style={cellStyle}>테마</th>
              <th style={cellStyle}>점수<br /><span style={thSub}>3일 평균</span></th>
              <th style={cellStyle}>단계</th>
              <th style={cellStyle}>10일 누적 초과<br /><span style={thSub}>시장 대비 / 테마 평균 대비</span></th>
              <th style={cellStyle}>수급 배지<br /><span style={thSub}>최근 5일</span></th>
              <th style={cellStyle}>미국 짝 (참고)</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((r) => {
              const open = openTheme === r.theme
              return [
                <tr key={r.theme} onClick={() => setOpenTheme(open ? null : r.theme)}
                  style={{ cursor: 'pointer', background: open ? '#f8fafc' : undefined }}>
                  <td style={{ ...cellStyle, whiteSpace: 'nowrap' }}>{r.rank}<RankChange rank={r.rank} prev={r.rank_prev} /></td>
                  <td style={{ ...cellStyle, fontWeight: 600 }}>
                    {open ? '▾' : '▸'} {r.theme}
                    {r.entry_flag === 'new' && <Chip style={{ marginLeft: 6, background: '#fef9c3', color: '#854d0e' }}>새 진입</Chip>}
                    {r.entry_flag && r.entry_flag !== 'new' && <Chip style={{ marginLeft: 6, ...STAGE_STYLE.과열 }}>늦은 진입</Chip>}
                  </td>
                  <td style={cellStyle}>{toNum(r.score3) === null ? '-' : toNum(r.score3).toFixed(1)}</td>
                  <td style={cellStyle}><StageChip stage={r.stage} /></td>
                  <td style={cellStyle}>
                    <span style={{ color: upDownColor(r.ex10) }}>{signed(r.ex10)}</span>
                    <span style={{ color: '#94a3b8' }}> / </span>
                    <span style={{ color: upDownColor(r.ex10_rel), fontSize: 13 }}>{signed(r.ex10_rel, 1, '%p')}</span>
                  </td>
                  <td style={cellStyle}>{r.flow_badge ? <Chip>{r.flow_badge}</Chip> : '-'}</td>
                  <td style={{ ...cellStyle, fontSize: 13 }}><UsPair row={r} /></td>
                </tr>,
                open && (
                  <tr key={`${r.theme}-detail`}>
                    <td colSpan={7} style={{ ...cellStyle, background: '#fcfcfd' }}>
                      <ThemeDetail
                        theme={r.theme}
                        picks={picks.filter((p) => p.theme === r.theme)}
                        hist={histByTheme[r.theme] || []}
                        sync={sync.filter((s) => s.theme === r.theme)}
                        nThemes={nThemes}
                      />
                    </td>
                  </tr>
                ),
              ]
            })}
          </tbody>
        </table>
      </div>
      {daily.length > TOP_N && (
        <button onClick={() => setShowAll(!showAll)} style={{ ...smallBtn(false), marginTop: 8 }}>
          {showAll ? `상위 ${TOP_N}개만 보기` : `나머지 ${daily.length - TOP_N}개 펼치기`}
        </button>
      )}
      <p style={noteStyle}>
        테마 이름을 누르면 3종목·순위 흐름·수급 흐름·연관 종목이 펼쳐집니다. 단계는 10일 누적 초과(시장 대비) 10% 이상 확산,
        25% 이상 과열입니다. 수급 배지와 미국 짝은 점수에 넣지 않은 참고 표시입니다. &quot;기관 주도&quot;에는 ETF 설정 자금(개인이 테마
        ETF를 사면 운용사가 구성종목을 사는 것)이 섞일 수 있습니다.
      </p>

      <h3 style={sectionTitle}>묶음 테마</h3>
      <BundleTable bundles={bundles} />

      <h3 style={sectionTitle}>이번 주 바뀐 것 <span style={thSub}>({mmdd(addDays(selectedDate, -6))} ~ {mmdd(selectedDate)})</span></h3>
      <WeeklyChanges changes={changes} newEtfs={newEtfs} />
    </div>
  )
}

// ---------------------------------------------------------------- 스타일 (기존 탭과 같은 표 모양)
const cellStyle = { border: '1px solid #ddd', padding: '8px', textAlign: 'left', verticalAlign: 'top' }
const noteStyle = { fontSize: 12, color: '#666', marginTop: 8 }
const thSub = { fontSize: 11, fontWeight: 400, color: '#64748b' }
const stripStyle = { padding: '8px 12px', borderRadius: 8, marginBottom: 12, fontSize: 14, lineHeight: 1.7 }
const cardStyle = { border: '1px solid #e2e8f0', borderRadius: 8, padding: '10px 12px', background: '#fff' }
const subTitle = { fontSize: 14, fontWeight: 700, color: '#1e293b', marginBottom: 6 }
const sectionTitle = { fontSize: 16, marginTop: 28, marginBottom: 8 }
const chartCaption = { fontSize: 12, color: '#64748b', marginBottom: 2 }
const axisTick = { fontSize: 11, fill: '#94a3b8' }
const tooltipStyle = { fontSize: '13px', borderRadius: '8px' }
const smallBtn = (active) => ({
  padding: '2px 10px',
  border: '1px solid #cbd5e1',
  borderRadius: 6,
  background: active ? '#1e293b' : '#fff',
  color: active ? '#fff' : '#334155',
  fontSize: 12,
  cursor: 'pointer',
})
