"use client";

import { useEffect, useMemo, useState } from "react";
import { Activity, AlertTriangle, ArrowDownRight, ArrowUpRight, BarChart3, Bell, BrainCircuit, CandlestickChart, ChevronDown, CircleDot, Clock3, Command, Cpu, Database, Gauge, Layers3, Newspaper, Radio, Search, Settings2, ShieldCheck, SlidersHorizontal, Sparkles, WalletCards } from "lucide-react";
import { api, type Analysis, type Candle, type Health, type WatchlistItem } from "@/lib/api";
import MarketChart from "@/components/MarketChart";

const timeframes = ["1m", "5m", "15m", "30m", "1h", "4h", "1D"];
const initialWatchlist: WatchlistItem[] = [
  ...["BTC","ETH","SOL","XRP"].map(symbol => ({symbol, asset_class:"crypto" as const, display_name:symbol})),
  ...["AAPL","NVDA","TSLA","MSFT","AMZN","META","QQQ","GOOGL"].map(symbol => ({symbol, asset_class:"stock" as const, display_name:symbol})),
];

export default function Home() {
  const [health, setHealth] = useState<Health | null>(null);
  const [watchlist, setWatchlist] = useState<WatchlistItem[]>(initialWatchlist);
  const [selected, setSelected] = useState<WatchlistItem>(initialWatchlist[0]);
  const [timeframe, setTimeframe] = useState("15m");
  const [candles, setCandles] = useState<Candle[]>([]);
  const [analysis, setAnalysis] = useState<Analysis | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [clock, setClock] = useState("");

  useEffect(() => {
    api.health().then(setHealth).catch(() => setHealth(null));
    api.watchlist().then(setWatchlist).catch(() => setWatchlist(initialWatchlist));
    const updateClock = () => setClock(new Date().toLocaleTimeString([], {hour:"2-digit", minute:"2-digit", second:"2-digit", hour12:false}));
    updateClock();
    const timer = window.setInterval(updateClock, 1000);
    return () => window.clearInterval(timer);
  }, []);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setError(null);
    setCandles([]);
    setAnalysis(null);
    Promise.all([
      api.candles(selected.symbol, selected.asset_class, timeframe),
      api.analysis(selected.symbol, selected.asset_class, timeframe),
    ]).then(([series, result]) => {
      if (cancelled) return;
      setCandles(series.candles);
      setAnalysis(result);
    }).catch((err: Error) => {
      if (!cancelled) setError(err.message);
    }).finally(() => { if (!cancelled) setLoading(false); });
    return () => { cancelled = true; };
  }, [selected, timeframe]);

  const crypto = useMemo(() => watchlist.filter(x => x.asset_class === "crypto"), [watchlist]);
  const stocks = useMemo(() => watchlist.filter(x => x.asset_class === "stock"), [watchlist]);
  const providerReady = Boolean(health?.provider_configured);

  return (
    <main className="shell">
      <aside className="sidebar">
        <div className="brand"><div className="brandMark"><Command size={19}/></div><div><b>ATLAS</b><span>TRADING INTELLIGENCE</span></div></div>
        <div className="sideLabel">WORKSPACE</div>
        <nav>
          <a className="navItem active"><BarChart3 size={17}/> Overview <span className="navDot"/></a>
          <a className="navItem"><CandlestickChart size={17}/> Chart lab</a>
          <a className="navItem"><BrainCircuit size={17}/> AI analyst <em>SOON</em></a>
          <a className="navItem"><SlidersHorizontal size={17}/> Market scanner <em>SOON</em></a>
          <a className="navItem"><Newspaper size={17}/> Market news <em>SOON</em></a>
        </nav>
        <div className="sideLabel watchLabel">WATCHLIST <span>{watchlist.length}</span></div>
        <div className="watchGroups">
          <div className="groupTitle">CRYPTO <span>24/7</span></div>
          {crypto.map(item => <button key={item.symbol} className={`watchItem ${selected.symbol===item.symbol?"selected":""}`} onClick={()=>setSelected(item)}><span className="assetIcon cryptoIcon">{item.symbol.slice(0,1)}</span><span className="assetName">{item.symbol}<small>{item.display_name}</small></span><span className="assetDash">—</span></button>)}
          <div className="groupTitle stockTitle">US EQUITIES <span>NYSE / NASDAQ</span></div>
          {stocks.map(item => <button key={item.symbol} className={`watchItem ${selected.symbol===item.symbol?"selected":""}`} onClick={()=>setSelected(item)}><span className="assetIcon stockIcon">{item.symbol.slice(0,1)}</span><span className="assetName">{item.symbol}<small>{item.display_name}</small></span><span className="assetDash">—</span></button>)}
        </div>
        <div className="sidebarBottom"><div className="avatar">AT</div><div><b>Local workspace</b><small>Research mode · No execution</small></div><Settings2 size={16}/></div>
      </aside>

      <section className="mainArea">
        <header className="topbar">
          <div className="breadcrumb"><span>Workspace</span><b>/</b> Overview</div>
          <div className="topActions"><div className="marketStatus"><span className="pulse"/> DATA {providerReady?"CONNECTED":"NOT CONFIGURED"}</div><button className="iconButton" aria-label="Notifications"><Bell size={17}/></button><div className="topClock"><Clock3 size={14}/>{clock || "--:--:--"} UTC/local</div></div>
        </header>

        <div className="content">
          <div className="pageHeading"><div><div className="eyebrow"><span/> MARKET INTELLIGENCE TERMINAL</div><h1>Market overview</h1><p>One workspace. Multiple markets. Evidence before execution.</p></div><button className="terminalButton"><Radio size={15}/> Research mode <ChevronDown size={14}/></button></div>

          <div className="notice"><ShieldCheck size={17}/><div><b>Signal discipline is active</b><span>Unvalidated strategies return WAIT. No simulated prices or fabricated signals.</span></div><span className="noticeTag">PROTECTED</span></div>

          <div className="metricGrid">
            <Metric icon={<WalletCards/>} label="MARKET UNIVERSE" value={`${watchlist.length} assets`} detail="4 crypto · 8 equities"/>
            <Metric icon={<Activity/>} label="DATA PROVIDER" value={providerReady?"Configured":"Not configured"} detail={providerReady?"Twelve Data adapter ready":"Add API key to enable quotes"}/>
            <Metric icon={<BrainCircuit/>} label="AI SIGNAL ENGINE" value="WAIT ONLY" detail="Until strategy validation"/>
            <Metric icon={<Gauge/>} label="ACTIVE TIMEFRAMES" value="7 intervals" detail="1m to 1D"/>
          </div>

          <div className="workspaceGrid">
            <section className="panel chartPanel">
              <div className="panelHeader"><div><div className="panelEyebrow">MARKET STRUCTURE <span className="livePill">PROVIDER DATA</span></div><h2>{selected.symbol}<small> / {selected.asset_class.toUpperCase()}</small></h2></div><button className="symbolButton">{selected.display_name}<ChevronDown size={14}/></button></div>
              <div className="chartToolbar"><div className="timeframes">{timeframes.map(tf=><button key={tf} className={timeframe===tf?"tfActive":""} onClick={()=>setTimeframe(tf)}>{tf}</button>)}</div><div className="chartTools"><Layers3 size={16}/><SlidersHorizontal size={16}/></div></div>
              {loading ? <div className="emptyState"><div className="loader"/><b>Requesting provider data</b><span>Waiting for verified candles and analysis…</span></div> :
                error ? <div className="emptyState errorState"><AlertTriangle size={25}/><b>Market data unavailable</b><span>{error}</span><small>Configure the provider key in backend/.env. No sample data is displayed.</small></div> :
                candles.length ? <><MarketChart candles={candles}/><div className="chartFoot"><span><i className="legendUp"/> Bullish candle</span><span><i className="legendDown"/> Bearish candle</span><span>{candles.length} provider candles</span></div></> :
                <div className="emptyState"><Database size={25}/><b>No verified candles</b><span>Connect a market-data provider to populate this chart.</span></div>}
            </section>

            <section className="panel signalPanel">
              <div className="panelHeader"><div><div className="panelEyebrow">AI DECISION ENGINE</div><h2>Trade assessment</h2></div><div className="aiIcon"><Sparkles size={17}/></div></div>
              <div className="signalDecision"><div className="waitIcon"><CircleDot size={22}/></div><div><b>{analysis?.signal.decision || "WAIT"}</b><span>{analysis?.signal.reason_code || "AWAITING_VALIDATION"}</span></div><span className="decisionBadge">NO TRADE</span></div>
              <p className="signalExplanation">{analysis?.signal.explanation || "A trade decision will only be considered after verified market data is available and a strategy passes validation."}</p>
              <div className="signalRows">
                <DataRow label="Signal confidence" value={analysis?.signal.confidence == null ? "Not calibrated" : `${analysis.signal.confidence}%`}/>
                <DataRow label="Entry zone" value="—"/>
                <DataRow label="Stop loss" value="—"/>
                <DataRow label="Take profit" value="—"/>
                <DataRow label="Data status" value={analysis?.data_status?.toUpperCase() || "UNAVAILABLE"}/>
              </div>
              <div className="disciplineNote"><ShieldCheck size={15}/> Strategy validation required before BUY / SELL activation.</div>
            </section>
          </div>

          <section className="panel indicatorPanel">
            <div className="panelHeader"><div><div className="panelEyebrow">COMPUTED FROM VERIFIED CANDLES</div><h2>Technical indicators</h2></div><span className="calculationTag"><Cpu size={13}/> LOCAL CALCULATION</span></div>
            <div className="indicatorGrid">
              <Indicator label="EMA 20" value={analysis?.indicators.ema_20}/>
              <Indicator label="EMA 50" value={analysis?.indicators.ema_50}/>
              <Indicator label="EMA 200" value={analysis?.indicators.ema_200}/>
              <Indicator label="RSI 14" value={analysis?.indicators.rsi_14}/>
              <Indicator label="MACD" value={analysis?.indicators.macd}/>
              <Indicator label="ATR 14" value={analysis?.indicators.atr_14}/>
            </div>
          </section>

          <div className="bottomGrid">
            <section className="panel compactPanel"><div className="panelHeader"><div><div className="panelEyebrow">MARKET SCANNER</div><h2>Opportunity radar</h2></div><Search size={17}/></div><div className="comingSoon"><Search size={20}/><b>Scanner not enabled</b><span>Will scan the configured universe after strategy rules are implemented.</span></div></section>
            <section className="panel compactPanel"><div className="panelHeader"><div><div className="panelEyebrow">SYSTEM INTEGRITY</div><h2>Data health</h2></div><ShieldCheck size={17}/></div><div className="healthRows"><DataRow label="Backend API" value={health?"ONLINE":"UNREACHABLE"}/><DataRow label="Market provider" value={providerReady?"CONFIGURED":"MISSING KEY"}/><DataRow label="Price integrity" value="NO MOCK DATA"/><DataRow label="Order execution" value="DISABLED"/></div></section>
          </div>
          <footer>ATLAS TRADING INTELLIGENCE <span>BUILD 0.1.0 · RESEARCH ONLY · NOT FINANCIAL ADVICE</span></footer>
        </div>
      </section>
    </main>
  );
}

function Metric({icon,label,value,detail}:{icon:React.ReactNode,label:string,value:string,detail:string}) {
  return <div className="metricCard"><div className="metricTop"><span>{label}</span><i>{icon}</i></div><b>{value}</b><small>{detail}</small></div>;
}
function DataRow({label,value}:{label:string,value:string}) {
  return <div className="dataRow"><span>{label}</span><b>{value}</b></div>;
}
function Indicator({label,value}:{label:string,value:number|undefined|null}) {
  return <div className="indicator"><span>{label}</span><b>{value == null ? "—" : value.toLocaleString(undefined,{maximumFractionDigits:4})}</b><small>{value == null ? "Insufficient data" : "Computed"}</small></div>;
}
