import { useEffect, useState } from 'react'
import { supabaseScreening } from '../lib/supabaseScreening'
import ScreeningThemes from './ScreeningThemes'

// 탭마다 따로 날짜 목록 / 선택 날짜 / 결과 / 종목명을 관리하는 조회 로직
function useScreeningData(table) {
  const [dates, setDates] = useState([])
  const [selectedDate, setSelectedDate] = useState(null)
  const [results, setResults] = useState([])
  const [stockNames, setStockNames] = useState({})
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState(null)

  useEffect(() => {
    async function fetchDates() {
      const { data, error } = await supabaseScreening
        .from(table)
        .select('trade_date')
        .order('trade_date', { ascending: false })

      if (error) {
        setError(error.message)
        setLoading(false)
        return
      }

      const uniqueDates = [...new Set(data.map((row) => row.trade_date))]
      setDates(uniqueDates)
      if (uniqueDates.length > 0) {
        setSelectedDate(uniqueDates[0])
      } else {
        setLoading(false)
      }
    }
    fetchDates()
  }, [table])

  useEffect(() => {
    if (!selectedDate) return

    async function fetchResults() {
      setLoading(true)
      const { data, error } = await supabaseScreening
        .from(table)
        .select('*')
        .eq('trade_date', selectedDate)
        .order('rank_in_result', { ascending: true })

      if (error) {
        setError(error.message)
        setLoading(false)
        return
      }

      setResults(data)

      const stockCodes = [...new Set(data.map((row) => row.stock_code))]
      if (stockCodes.length > 0) {
        const { data: stockData, error: stockError } = await supabaseScreening
          .from('stock_master')
          .select('stock_code, stock_name')
          .in('stock_code', stockCodes)

        if (!stockError && stockData) {
          const nameMap = {}
          stockData.forEach((s) => {
            nameMap[s.stock_code] = s.stock_name
          })
          setStockNames(nameMap)
        } else {
          setStockNames({})
        }
      } else {
        setStockNames({})
      }

      setLoading(false)
    }
    fetchResults()
  }, [table, selectedDate])

  return { dates, selectedDate, setSelectedDate, results, stockNames, loading, error }
}

// DB 값이 문자열로 올 수 있어 Number()로 바꾸고, 비었거나 숫자가 아니면 null
function toNum(v) {
  if (v === null || v === undefined || v === '') return null
  const n = Number(v)
  return Number.isNaN(n) ? null : n
}

// 점수: 값 × 100, 소수 1자리 (0.9546 → 95.5)
function formatScore(v) {
  const n = toNum(v)
  return n === null ? '-' : (n * 100).toFixed(1)
}

// 부호 포함 소수 1자리 + % (+12.5%, -1.0%, 0.0%)
function formatSignedPct(v) {
  const n = toNum(v)
  if (n === null) return '-'
  const fixed = n.toFixed(1)
  if (Number(fixed) === 0) return '0.0%'
  return `${Number(fixed) > 0 ? '+' : ''}${fixed}%`
}

function formatPct(v) {
  const n = toNum(v)
  return n === null ? '-' : `${n.toFixed(1)}%`
}

// 원 → 억 원, 소수 1자리 (6290000000 → 62.9억)
function formatEok(v) {
  const n = toNum(v)
  return n === null ? '-' : `${(n / 100000000).toFixed(1)}억`
}

function formatStrongDays(v) {
  const n = toNum(v)
  return n === null ? '-' : `${n}/5일`
}

// 한국 방식: 양수 빨강, 음수 파랑, 0과 null은 기본색
function returnColor(v) {
  const n = toNum(v)
  if (n === null) return undefined
  const rounded = Number(n.toFixed(1))
  if (rounded > 0) return 'red'
  if (rounded < 0) return 'blue'
  return undefined
}

function DateSelect({ dates, selectedDate, onChange }) {
  return (
    <select
      value={selectedDate || ''}
      onChange={(e) => onChange(e.target.value)}
      style={{ marginBottom: 16, padding: 8 }}
    >
      {dates.map((d) => (
        <option key={d} value={d}>{d}</option>
      ))}
    </select>
  )
}

function ConsecutiveTab() {
  const { dates, selectedDate, setSelectedDate, results, stockNames, loading, error } =
    useScreeningData('screening_results')

  if (loading) return <div style={{ padding: 24 }}>불러오는 중...</div>
  if (error) return <div style={{ padding: 24, color: 'red' }}>에러: {error}</div>

  return (
    <div>
      <DateSelect dates={dates} selectedDate={selectedDate} onChange={setSelectedDate} />

      {results.length === 0 ? (
        <p>해당 날짜에 통과한 종목이 없습니다.</p>
      ) : (
        <>
          <table style={{ width: '100%', borderCollapse: 'collapse' }}>
            <thead>
              <tr>
                <th style={cellStyle}>순위</th>
                <th style={cellStyle}>종목코드</th>
                <th style={cellStyle}>종목명</th>
                <th style={cellStyle}>외국인 연속일</th>
                <th style={cellStyle}>기관 연속일</th>
                <th style={cellStyle}>거래량 점수</th>
                <th style={cellStyle}>거래대금 점수</th>
                <th style={cellStyle}>등락률 점수</th>
                <th style={cellStyle}>종합점수</th>
              </tr>
            </thead>
            <tbody>
              {results.map((row) => (
                <tr key={row.id}>
                  <td style={cellStyle}>{row.rank_in_result}</td>
                  <td style={cellStyle}>{row.stock_code}</td>
                  <td style={cellStyle}>{stockNames[row.stock_code] || '-'}</td>
                  <td style={cellStyle}>{row.foreign_streak_days}</td>
                  <td style={cellStyle}>{row.inst_streak_days}</td>
                  <td style={cellStyle}>{formatScore(row.volume_surge_pct)}</td>
                  <td style={cellStyle}>{formatScore(row.trading_value_pct)}</td>
                  <td style={cellStyle}>{formatScore(row.change_rate_pct)}</td>
                  <td style={cellStyle}>{formatScore(row.final_score)}</td>
                </tr>
              ))}
            </tbody>
          </table>
          <p style={noteStyle}>점수는 그날 후보들 사이의 상대 순위(0~100)입니다</p>
        </>
      )}
    </div>
  )
}

function GradualTab() {
  const { dates, selectedDate, setSelectedDate, results, stockNames, loading, error } =
    useScreeningData('gradual_screening_results')

  if (loading) return <div style={{ padding: 24 }}>불러오는 중...</div>
  if (error) return <div style={{ padding: 24, color: 'red' }}>에러: {error}</div>

  return (
    <div>
      <DateSelect dates={dates} selectedDate={selectedDate} onChange={setSelectedDate} />

      {results.length === 0 ? (
        <p>해당 날짜에 통과한 종목이 없습니다.</p>
      ) : (
        <>
          <table style={{ width: '100%', borderCollapse: 'collapse' }}>
            <thead>
              <tr>
                <th style={cellStyle}>순위</th>
                <th style={cellStyle}>종목코드</th>
                <th style={cellStyle}>종목명</th>
                <th style={cellStyle}>20일 수익률</th>
                <th style={cellStyle}>5일 수익률</th>
                <th style={cellStyle}>수급일수</th>
                <th style={cellStyle}>수급강도</th>
                <th style={cellStyle}>5일 순매수</th>
                <th style={cellStyle}>거래대금</th>
                <th style={cellStyle}>등락률</th>
              </tr>
            </thead>
            <tbody>
              {results.map((row) => (
                <tr key={row.id ?? row.stock_code}>
                  <td style={cellStyle}>{row.rank_in_result}</td>
                  <td style={cellStyle}>{row.stock_code}</td>
                  <td style={cellStyle}>{stockNames[row.stock_code] || '-'}</td>
                  <td style={{ ...cellStyle, color: returnColor(row.ret20_pct) }}>
                    {formatSignedPct(row.ret20_pct)}
                  </td>
                  <td style={{ ...cellStyle, color: returnColor(row.ret5_pct) }}>
                    {formatSignedPct(row.ret5_pct)}
                  </td>
                  <td style={cellStyle}>{formatStrongDays(row.strong_days)}</td>
                  <td style={cellStyle}>{formatPct(row.intensity_pct)}</td>
                  <td style={cellStyle}>{formatEok(row.net_buy_5d)}</td>
                  <td style={cellStyle}>{formatEok(row.trading_value)}</td>
                  <td style={{ ...cellStyle, color: returnColor(row.change_rate) }}>
                    {formatSignedPct(row.change_rate)}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          <p style={noteStyle}>
            수급강도 = 최근 5거래일 (외국인+기관) 순매수 합계 ÷ 거래대금 합계. 당일 급등락 종목이
            섞일 수 있으니 차트를 확인하세요.
          </p>
        </>
      )}
    </div>
  )
}

// SCREENING-PATCH 023: 수집 상태 표시 — 최근 수집 결과와, 수집 기록이 없는 평일을 알려 준다.
// 평일에는 휴장일에도 수집이 돌아 run_log가 남으므로, 평일에 기록이 없으면 알람이 안 돈 것이다
// (2026-12-07 사례: DB 서버가 멈춰 있던 시각이라 알람이 실행되지 않음).
const WEEKDAY_KO = ['일', '월', '화', '수', '목', '금', '토']

function kstToday() {
  // 한국 시각 기준 오늘 날짜(YYYY-MM-DD)와 시·분
  const kst = new Date(Date.now() + 9 * 60 * 60 * 1000)
  return { date: kst.toISOString().slice(0, 10), minutes: kst.getUTCHours() * 60 + kst.getUTCMinutes() }
}

function shortDate(iso) {
  const d = new Date(`${iso}T00:00:00Z`)
  return `${iso.slice(5, 7)}-${iso.slice(8, 10)}(${WEEKDAY_KO[d.getUTCDay()]})`
}

function missingWeekdays(runDates, fromIso, toIso) {
  // fromIso ~ toIso 사이 평일 중 run_log에 기록이 없는 날
  const have = new Set(runDates)
  const out = []
  const d = new Date(`${fromIso}T00:00:00Z`)
  const end = new Date(`${toIso}T00:00:00Z`)
  while (d <= end) {
    const day = d.getUTCDay()
    const iso = d.toISOString().slice(0, 10)
    if (day !== 0 && day !== 6 && !have.has(iso)) out.push(iso)
    d.setUTCDate(d.getUTCDate() + 1)
  }
  return out
}

function CollectionStatus() {
  const [logs, setLogs] = useState(null)

  useEffect(() => {
    async function fetchLogs() {
      const { data, error } = await supabaseScreening
        .from('run_log')
        .select('run_date, status, stocks_processed, error_message, started_at')
        .order('started_at', { ascending: false })
        .limit(20)
      if (error) {
        // 권한이 없거나 조회에 실패하면 표시만 생략한다 (결과 화면은 그대로 동작)
        console.warn('run_log 조회 실패:', error.message)
        return
      }
      setLogs(data)
    }
    fetchLogs()
  }, [])

  if (!logs || logs.length === 0) return null

  const latest = logs[0]
  const { date: today, minutes } = kstToday()
  // 오늘 수집은 17:30 KST 이후에만 "있어야 하는 날"로 본다 (16:15 시작, 약 1시간 소요)
  const checkTo = minutes >= 17 * 60 + 30 ? today : (() => {
    const d = new Date(`${today}T00:00:00Z`)
    d.setUTCDate(d.getUTCDate() - 1)
    return d.toISOString().slice(0, 10)
  })()
  // 최근 14일만 본다 (빠진 날을 되채운 뒤에도 경고가 몇 주씩 남지 않게)
  const since = new Date(`${today}T00:00:00Z`)
  since.setUTCDate(since.getUTCDate() - 14)
  const sinceIso = since.toISOString().slice(0, 10)
  const oldestLog = logs[logs.length - 1].run_date
  const from = oldestLog > sinceIso ? oldestLog : sinceIso
  const recent = logs.filter((l) => l.run_date >= from)
  const missing = missingWeekdays(recent.map((l) => l.run_date), from, checkTo)
  const warnings = []
  if (latest.status !== 'success') warnings.push(`최근 수집 실패: ${latest.error_message || ''}`)
  if (missing.length > 0) warnings.push(`수집 기록이 없는 평일: ${missing.map(shortDate).join(', ')}`)
  // 재조회 뒤에도 전일값으로 남은 종목이 있는 날 (error_message의 "남음 N"이 0이 아닌 경우)
  const fallbackLog = recent.find((l) => /전일값 대체.*남음 [1-9]/.test(l.error_message || ''))
  if (fallbackLog) warnings.push(`${shortDate(fallbackLog.run_date)} ${fallbackLog.error_message}`)

  return (
    <div style={{ fontSize: 13, marginBottom: 12, color: '#555' }}>
      최근 수집: {shortDate(latest.run_date)} {latest.status === 'success' ? '성공' : '실패'} ·{' '}
      {(latest.stocks_processed ?? 0).toLocaleString()}종목
      {warnings.map((w) => (
        <div key={w} style={{ color: '#b45309', marginTop: 4 }}>
          ⚠ {w}
        </div>
      ))}
    </div>
  )
}

function Screening() {
  const [tab, setTab] = useState('consecutive')

  return (
    <div style={{ padding: 24 }}>
      <h2>스크리닝 결과</h2>
      <CollectionStatus />

      <div style={{ marginBottom: 16 }}>
        <button
          onClick={() => setTab('consecutive')}
          style={tabStyle(tab === 'consecutive')}
        >
          연속 수급
        </button>
        <button onClick={() => setTab('gradual')} style={tabStyle(tab === 'gradual')}>
          완만한 우상향
        </button>
        <button onClick={() => setTab('themes')} style={tabStyle(tab === 'themes')}>
          주도 테마
        </button>
      </div>

      {tab === 'consecutive' && <ConsecutiveTab />}
      {tab === 'gradual' && <GradualTab />}
      {tab === 'themes' && <ScreeningThemes />}
    </div>
  )
}

const cellStyle = { border: '1px solid #ddd', padding: '8px', textAlign: 'left' }
const noteStyle = { fontSize: 12, color: '#666', marginTop: 8 }
const tabStyle = (active) => ({
  padding: '8px 16px',
  marginRight: 8,
  border: '1px solid #ddd',
  borderBottom: active ? '2px solid #333' : '1px solid #ddd',
  background: active ? '#f0f0f0' : '#fff',
  fontWeight: active ? 'bold' : 'normal',
  cursor: 'pointer',
})

export default Screening
