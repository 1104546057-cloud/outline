/* eslint-disable react/prop-types */
import { useState } from 'react'
import '../styles/StatisticsAnalysis.css'

const timeRanges = [
  { key: 'today', label: '今日' },
  { key: 'week', label: '近7天' },
  { key: 'month', label: '近30天' },
  { key: 'year', label: '全年度' },
]

const kpis = [
  {
    icon: 'task',
    label: '巡检任务完成率',
    code: 'MISSION COMPLETION',
    value: '98.5',
    unit: '%',
    note: '月度目标 95% · 昨日环比 ↑1.2%',
    tone: 'cyan',
    progress: 98.5,
  },
  {
    icon: 'shield',
    label: '告警处置闭环率',
    code: 'ALERT RESOLUTION',
    value: '99.2',
    unit: '%',
    note: '平均响应 4.8min · 已闭环 46/47',
    tone: 'green',
    progress: 99.2,
  },
  {
    icon: 'device',
    label: '巡检设备在线率',
    code: 'DEVICE AVAILABILITY',
    value: '94.7',
    unit: '%',
    note: '在巡 12 · 待命 6 · 维护 1',
    tone: 'blue',
    progress: 94.7,
  },
  {
    icon: 'events',
    label: 'AI 识别事件总数',
    code: 'RECOGNITION EVENTS',
    value: '2,480',
    unit: '条',
    note: '人员 992 · 车辆 694 · 异常 794',
    tone: 'orange',
    progress: 82,
  },
]

const distributionData = [
  { label: '人员识别', pct: 40, count: '992 次', color: '#2bd2ff' },
  { label: '车辆通行', pct: 28, count: '694 次', color: '#2385ff' },
  { label: '周界安全', pct: 18, count: '446 次', color: '#ffb64a' },
  { label: '设备告警', pct: 14, count: '348 次', color: '#ff5b72' },
]

const regionOverview = [
  { name: '东区科研实验楼', completion: 98.4, tasks: '48 / 48 轮', alerts: '2 起', uptime: '100%', grade: '优秀', tone: 'success' },
  { name: '南门主干道与停车区', completion: 94.2, tasks: '36 / 38 轮', alerts: '9 起', uptime: '95.2%', grade: '重点关注', tone: 'warning' },
  { name: '中心图书馆与教学连廊', completion: 99.1, tasks: '52 / 52 轮', alerts: '3 起', uptime: '100%', grade: '优秀', tone: 'success' },
  { name: '西区宿舍与生活广场', completion: 96.0, tasks: '40 / 41 轮', alerts: '5 起', uptime: '96.8%', grade: '良好', tone: 'info' },
]

const capabilities = [
  { id: '01', title: '巡检效能分析', desc: '巡检覆盖率、路线耗时及达标率综合评估', status: '设计完成', tone: 'cyan' },
  { id: '02', title: '智能目标研判', desc: '人员/车牌时空轨迹与高频出入交叉比对', status: '开发中', tone: 'blue' },
  { id: '03', title: '设备健康度画像', desc: '电池损耗、遥测延迟与机械故障预警建模', status: '待接入', tone: 'muted' },
  { id: '04', title: '区域安全热力', desc: '校园人车聚集度与告警高发空间分布研判', status: '规划中', tone: 'muted' },
  { id: '05', title: '长周期趋势研判', desc: '按周/月巡检历史数据的周期性回归与预判', status: '规划中', tone: 'muted' },
]

const roadmapSteps = [
  { step: '01', title: '需求与口径对齐', desc: '指标口径定义与研判规则评审', status: '已达成', tone: 'done' },
  { step: '02', title: '多源数据管道接入', desc: '巡检成果、视频识别与遥测汇聚', status: '当前阶段', tone: 'active' },
  { step: '03', title: '研判分析模型上线', desc: '态势研判、热力计算与画像生成', status: '规划中', tone: 'pending' },
  { step: '04', title: '全景研判看板发布', desc: '统计研判大屏、报表导出与多端联动', status: '规划中', tone: 'pending' },
]

function Icon({ name, size = 18 }) {
  const paths = {
    task: (
      <>
        <rect x="5" y="4" width="14" height="17" rx="2" />
        <path d="M9 4V2h6v2M9 9h6m-6 4h6m-6 4h4" />
      </>
    ),
    shield: (
      <>
        <path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z" />
        <path d="m9 12 2 2 4-4" />
      </>
    ),
    device: (
      <>
        <rect x="4" y="4" width="16" height="16" rx="3" />
        <path d="M9 9h6v6H9zM9 1v3m6-3v3M9 20v3m6-3v3M20 9h3m-3 6h3M1 9h3m-3 6h3" />
      </>
    ),
    events: (
      <>
        <circle cx="12" cy="12" r="8" />
        <path d="M12 2v4m0 12v4M2 12h4m12 0h4" />
        <circle cx="12" cy="12" r="3" />
      </>
    ),
  }

  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.8"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      {paths[name] || paths.task}
    </svg>
  )
}

function Panel({ title, code, badge = '示意数据', className = '', headerExtra = null, children }) {
  return (
    <section className={`stats-panel ${className}`}>
      <div className="stats-panel-corner top-left" />
      <div className="stats-panel-corner top-right" />
      <div className="stats-panel-corner bottom-left" />
      <div className="stats-panel-corner bottom-right" />
      <header className="stats-panel-heading">
        <div className="stats-heading-left">
          <span className="stats-heading-mark" />
          <h2>{title}</h2>
          <small>{code}</small>
        </div>
        <div className="stats-heading-right">
          {headerExtra}
          {badge && <span className="stats-panel-badge">{badge}</span>}
        </div>
      </header>
      <div className="stats-panel-content">{children}</div>
    </section>
  )
}

function TrendLineChart() {
  return (
    <div className="stats-mock-trend">
      <div className="trend-chart-header">
        <div className="trend-legend">
          <span className="legend-item cyan">
            <i />
            巡检任务频次 (次)
          </span>
          <span className="legend-item amber">
            <i />
            异常告警波动 (起)
          </span>
        </div>
        <span className="trend-watermark">示意 · 周期拟合模拟曲线</span>
      </div>

      <div className="trend-svg-wrap">
        <svg viewBox="0 0 640 170" preserveAspectRatio="none" className="trend-svg">
          <defs>
            <linearGradient id="trendGradCyan" x1="0" y1="0" x2="0" y2="1">
              <stop offset="0%" stopColor="#2bd2ff" stopOpacity="0.32" />
              <stop offset="100%" stopColor="#2bd2ff" stopOpacity="0.01" />
            </linearGradient>
            <linearGradient id="trendGradAmber" x1="0" y1="0" x2="0" y2="1">
              <stop offset="0%" stopColor="#ffb64a" stopOpacity="0.22" />
              <stop offset="100%" stopColor="#ffb64a" stopOpacity="0.01" />
            </linearGradient>
          </defs>

          {/* Grid lines */}
          <line x1="40" y1="25" x2="620" y2="25" className="trend-grid-line" />
          <line x1="40" y1="60" x2="620" y2="60" className="trend-grid-line" />
          <line x1="40" y1="95" x2="620" y2="95" className="trend-grid-line" />
          <line x1="40" y1="130" x2="620" y2="130" className="trend-grid-line base" />

          {/* Y Axis text */}
          <text x="32" y="29" className="trend-axis-text">80</text>
          <text x="32" y="64" className="trend-axis-text">60</text>
          <text x="32" y="99" className="trend-axis-text">40</text>
          <text x="32" y="134" className="trend-axis-text">20</text>

          {/* Area 1: Tasks */}
          <path
            d="M 50 110 C 95 106, 115 95, 145 92 C 190 88, 205 56, 240 52 C 285 48, 305 40, 340 38 C 385 36, 400 66, 435 64 C 475 62, 495 38, 530 35 C 570 32, 590 44, 610 42 L 610 130 L 50 130 Z"
            fill="url(#trendGradCyan)"
          />
          {/* Line 1: Tasks */}
          <path
            d="M 50 110 C 95 106, 115 95, 145 92 C 190 88, 205 56, 240 52 C 285 48, 305 40, 340 38 C 385 36, 400 66, 435 64 C 475 62, 495 38, 530 35 C 570 32, 590 44, 610 42"
            fill="none"
            stroke="#2bd2ff"
            strokeWidth="2.4"
            className="trend-path cyan"
          />

          {/* Area 2: Alerts */}
          <path
            d="M 50 126 C 95 125, 115 122, 145 120 C 190 118, 205 108, 240 105 C 285 102, 305 92, 340 90 C 385 88, 400 116, 435 114 C 475 112, 495 84, 530 80 C 570 78, 590 94, 610 92 L 610 130 L 50 130 Z"
            fill="url(#trendGradAmber)"
          />
          {/* Line 2: Alerts */}
          <path
            d="M 50 126 C 95 125, 115 122, 145 120 C 190 118, 205 108, 240 105 C 285 102, 305 92, 340 90 C 385 88, 400 116, 435 114 C 475 112, 495 84, 530 80 C 570 78, 590 94, 610 92"
            fill="none"
            stroke="#ffb64a"
            strokeWidth="2"
            strokeDasharray="4 3"
            className="trend-path amber"
          />

          {/* Key point dots (Tasks) */}
          <circle cx="50" cy="110" r="3" className="trend-dot cyan" />
          <circle cx="145" cy="92" r="3" className="trend-dot cyan" />
          <circle cx="240" cy="52" r="3.5" className="trend-dot cyan" />
          <circle cx="340" cy="38" r="3.5" className="trend-dot cyan" />
          <circle cx="435" cy="64" r="3" className="trend-dot cyan" />
          <circle cx="530" cy="35" r="4" className="trend-dot cyan highlight" />
          <circle cx="610" cy="42" r="3" className="trend-dot cyan" />

          {/* Key point dots (Alerts) */}
          <circle cx="50" cy="126" r="2.5" className="trend-dot amber" />
          <circle cx="145" cy="120" r="2.5" className="trend-dot amber" />
          <circle cx="240" cy="105" r="2.5" className="trend-dot amber" />
          <circle cx="340" cy="90" r="2.5" className="trend-dot amber" />
          <circle cx="435" cy="114" r="2.5" className="trend-dot amber" />
          <circle cx="530" cy="80" r="3" className="trend-dot amber" />
          <circle cx="610" cy="92" r="2.5" className="trend-dot amber" />

          {/* X Axis text */}
          <text x="50" y="152" className="trend-axis-text center">00:00</text>
          <text x="145" y="152" className="trend-axis-text center">04:00</text>
          <text x="240" y="152" className="trend-axis-text center">08:00</text>
          <text x="340" y="152" className="trend-axis-text center">12:00</text>
          <text x="435" y="152" className="trend-axis-text center">16:00</text>
          <text x="530" y="152" className="trend-axis-text center">20:00</text>
          <text x="610" y="152" className="trend-axis-text center">24:00</text>
        </svg>
      </div>
    </div>
  )
}

function DonutDistributionChart() {
  return (
    <div className="stats-mock-distribution">
      <div className="donut-graphic-wrap">
        <svg viewBox="0 0 150 150" className="donut-svg">
          {/* Background circle track */}
          <circle cx="75" cy="75" r="54" className="donut-track" />

          {/* Segment 1: 40% (length: 133.7, offset: 0) */}
          <circle
            cx="75"
            cy="75"
            r="54"
            className="donut-segment cyan"
            strokeDasharray="133.7 339.3"
            strokeDashoffset="0"
          />

          {/* Segment 2: 28% (length: 93.0, offset: -135.7) */}
          <circle
            cx="75"
            cy="75"
            r="54"
            className="donut-segment blue"
            strokeDasharray="93.0 339.3"
            strokeDashoffset="-135.7"
          />

          {/* Segment 3: 18% (length: 59.1, offset: -230.7) */}
          <circle
            cx="75"
            cy="75"
            r="54"
            className="donut-segment amber"
            strokeDasharray="59.1 339.3"
            strokeDashoffset="-230.7"
          />

          {/* Segment 4: 14% (length: 45.5, offset: -291.8) */}
          <circle
            cx="75"
            cy="75"
            r="54"
            className="donut-segment red"
            strokeDasharray="45.5 339.3"
            strokeDashoffset="-291.8"
          />

          {/* Center decorative ring */}
          <circle cx="75" cy="75" r="42" className="donut-inner-ring" />
        </svg>

        <div className="donut-center-copy">
          <strong>2,480</strong>
          <span>事件总计</span>
          <small>[ 示意 ]</small>
        </div>
      </div>

      <div className="donut-legend-list">
        {distributionData.map(item => (
          <div className="donut-legend-item" key={item.label}>
            <div className="legend-label-row">
              <span className="legend-dot" style={{ backgroundColor: item.color }} />
              <span className="legend-title">{item.label}</span>
              <span className="legend-value">{item.count}</span>
              <span className="legend-pct">{item.pct}%</span>
            </div>
            <div className="legend-bar-track">
              <div
                className="legend-bar-fill"
                style={{ width: `${item.pct}%`, backgroundColor: item.color, boxShadow: `0 0 8px ${item.color}66` }}
              />
            </div>
          </div>
        ))}
      </div>
    </div>
  )
}

function RegionalOverview() {
  return (
    <div className="stats-regional-overview">
      <div className="regional-table">
        <div className="regional-thead">
          <span>区域名称</span>
          <span>任务达成率</span>
          <span>执行轮次</span>
          <span>告警拦截</span>
          <span>设备完好度</span>
          <span>综合评价</span>
        </div>
        <div className="regional-tbody">
          {regionOverview.map(row => (
            <div className="regional-tr" key={row.name}>
              <div className="regional-td-name">
                <i className="td-mark" />
                <strong>{row.name}</strong>
              </div>

              <div className="regional-td-rate">
                <div className="rate-bar-track">
                  <div className="rate-bar-fill" style={{ width: `${row.completion}%` }} />
                </div>
                <b>{row.completion}%</b>
              </div>

              <div className="regional-td-stat">{row.tasks}</div>
              <div className="regional-td-stat alert-num">{row.alerts}</div>
              <div className="regional-td-stat">{row.uptime}</div>

              <div className="regional-td-badge">
                <span className={`stats-status-pill ${row.tone}`}>{row.grade}</span>
              </div>
            </div>
          ))}
        </div>
      </div>
      <footer className="regional-footer">
        <span>* 注：以上数据基于历史基线模拟生成，支持多源数据管道接入后实时动态汇聚与单点下钻。</span>
      </footer>
    </div>
  )
}

function StatisticsAnalysis() {
  const [activeRange, setActiveRange] = useState('today')

  return (
    <div className="statistics-analysis-page" id="statistics-analysis-page">
      <div className="stats-ambient" />

      {/* Page Header */}
      <header className="stats-header">
        <div className="stats-header-info">
          <span className="stats-kicker">DATA INTELLIGENCE &amp; STATISTICAL ANALYSIS</span>
          <div className="stats-title-row">
            <h1>数据统计研判系统</h1>
            <span className="stats-status-badge">
              <i className="badge-pulse" />
              建设中 · 原型预览模式
            </span>
          </div>
          <p>全域巡检效能评估 · 智能识别态势 · 安全预警多维研判 · 巡逻设备运行画像</p>
        </div>

        <div className="stats-header-tools">
          <div className="stats-time-tabs" role="tablist" aria-label="统计时间范围">
            {timeRanges.map(item => (
              <button
                key={item.key}
                type="button"
                className={`stats-time-tab ${activeRange === item.key ? 'active' : ''}`}
                onClick={() => setActiveRange(item.key)}
              >
                {item.label}
              </button>
            ))}
          </div>
          <span className="stats-mock-indicator">
            <span className="mock-dot" />
            骨架预演中
          </span>
        </div>
      </header>

      {/* Main Content Layout */}
      <div className="stats-content">
        {/* KPI Metrics */}
        <section className="stats-kpi-grid" aria-label="统计指标概览">
          {kpis.map(item => (
            <article className={`stats-kpi-card ${item.tone}`} key={item.code}>
              <div className="stats-kpi-icon-wrap">
                <Icon name={item.icon} size={20} />
              </div>

              <div className="stats-kpi-body">
                <div className="stats-kpi-head">
                  <span>{item.label}</span>
                  <small className="stats-kpi-tag">示意</small>
                </div>

                <div className="stats-kpi-value">
                  {item.value}
                  <em>{item.unit}</em>
                </div>

                <div className="stats-kpi-progress">
                  <div
                    className="kpi-progress-fill"
                    style={{ width: `${item.progress}%` }}
                  />
                </div>

                <div className="stats-kpi-foot">
                  <i />
                  {item.note}
                </div>
              </div>
            </article>
          ))}
        </section>

        {/* Charts Row */}
        <section className="stats-chart-grid">
          <Panel
            title="巡检与告警趋势研判"
            code="TREND ANALYSIS"
            badge="示意数据"
            className="trend-panel"
          >
            <TrendLineChart />
          </Panel>

          <Panel
            title="识别与告警类型分布"
            code="TYPE DISTRIBUTION"
            badge="示意分布"
            className="distribution-panel"
          >
            <DonutDistributionChart />
          </Panel>
        </section>

        {/* Data Overview Row */}
        <section className="stats-overview-section">
          <Panel
            title="区域巡检效能总览"
            code="REGIONAL PERFORMANCE OVERVIEW"
            badge="原型示意"
            className="overview-panel"
          >
            <RegionalOverview />
          </Panel>
        </section>

        {/* Bottom Section: Capabilities + Roadmap */}
        <section className="stats-bottom-grid">
          <Panel
            title="计划研判能力清单"
            code="PLANNED CAPABILITIES"
            badge="5项规划"
            className="capability-panel"
          >
            <div className="capability-list">
              {capabilities.map(item => (
                <div className="capability-row" key={item.id}>
                  <span className="capability-id">{item.id}</span>
                  <div className="capability-meta">
                    <strong>{item.title}</strong>
                    <span>{item.desc}</span>
                  </div>
                  <span className={`capability-status ${item.tone}`}>
                    {item.status === '开发中' && <i className="status-blink" />}
                    {item.status}
                  </span>
                </div>
              ))}
            </div>
          </Panel>

          <Panel
            title="上线演进节奏"
            code="RELEASE ROADMAP"
            badge="当前阶段: 02"
            className="roadmap-panel"
          >
            <div className="roadmap-track">
              <div className="roadmap-line" />
              {roadmapSteps.map(step => (
                <div className={`roadmap-step ${step.tone}`} key={step.step}>
                  <div className="step-circle">
                    <i>{step.step}</i>
                    {step.tone === 'active' && <span className="step-halo" />}
                  </div>
                  <div className="step-info">
                    <strong>{step.title}</strong>
                    <span>{step.desc}</span>
                  </div>
                  <span className={`step-badge ${step.tone}`}>
                    {step.status}
                  </span>
                </div>
              ))}
            </div>
          </Panel>
        </section>
      </div>
    </div>
  )
}

export default StatisticsAnalysis
