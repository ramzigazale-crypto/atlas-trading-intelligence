"use client";

/**
 * ATLAS dashboard: Market Overview → AI Market Outlook → Top
 * Opportunities → Market Watchlist → Asset Analysis (Decision
 * Center + compact chart + Historical Patterns) → Performance
 * (simulated tracker) → News & Events (free public RSS).
 *
 * Data discipline:
 * - Overview/opportunities/watchlist come from ONE cache-first
 *   /api/v1/overview payload (0 provider credits).
 * - Scanner refresh is manual and budgeted server-side (background
 *   priority, per-run + daily caps); it never auto-spends.
 * - Optional auto-refresh every 5 minutes re-reads the cache-only
 *   overview while the tab is visible (0 credits).
 * - Asset analysis is one combined request per asset/timeframe with
 *   AbortController; visible chart TFs are 15m/1h/4h/1D only.
 */

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  Activity, BarChart3, BrainCircuit, CandlestickChart, Clock3, Command,
  Database, Gauge, Newspaper, RefreshCw, Search, ShieldCheck, WalletCards,
} from "lucide-react";
import {
  api, ApiError, type AssetAnalysis, type Health, type Opportunity,
  type Overview, type WatchlistItem,
} from "@/lib/api";
import { formatAge, formatPrice, formatTime } from "@/lib/format";
import AssetAnalysisSection from "@/components/AssetAnalysis";
import {
  AiOutlookSection, MarketOverviewSection, NewsEventsSection,
  TopOpportunitiesSection, WatchlistSection, type SectionProps,
} from "@/components/DashboardSections";
import { DataRow } from "@/components/DecisionCenter";
import { PerformanceSection } from "@/components/MemorySections";

const initialWatchlist: WatchlistItem[] = [
  ...["BTC", "ETH", "SOL", "XRP"].map(symbol => ({
    symbol, asset_class: "crypto" as const, display_name: symbol,
  })),
  ...["AAPL", "NVDA", "TSLA", "MSFT", "AMZN", "META", "QQQ", "GOOGL"].map(symbol => ({
    symbol, asset_class: "stock" as const, display_name: symbol,
  })),
];

const NAV = [
  {href: "#overview", label: "Market overview", icon: <BarChart3 size={17} />},
  {href: "#outlook", label: "AI outlook", icon: <BrainCircuit size={17} />},
  {href: "#opportunities", label: "Top opportunities", icon: <Search size={17} />},
  {href: "#watchlist", label: "Watchlist", icon: <WalletCards size={17} />},
  {href: "#analysis", label: "Asset analysis", icon: <CandlestickChart size={17} />},
  {href: "#performance", label: "Performance", icon: <Gauge size={17} />},
  {href: "#news", label: "News & events", icon: <Newspaper size={17} />},
];

export default function Home() {
  const [health, setHealth] = useState<Health | null>(null);
  const [overview, setOverview] = useState<Overview | null>(null);
  const [overviewLoading, setOverviewLoading] = useState(true);
  const [overviewError, setOverviewError] = useState<Error | null>(null);
  const [refreshingScanner, setRefreshingScanner] = useState(false);
  const [selected, setSelected] = useState<WatchlistItem>(initialWatchlist[0]);
  const [timeframe, setTimeframe] = useState("15m");
  const [analysis, setAnalysis] = useState<AssetAnalysis | null>(null);
  const [analysisError, setAnalysisError] = useState<Error | null>(null);
  const [analysisLoading, setAnalysisLoading] = useState(false);
  const [clock, setClock] = useState("");
  const [analysisNonce, setAnalysisNonce] = useState(0);
  const overviewAbort = useRef<AbortController | null>(null);

  const loadOverview = useCallback(async (refresh: boolean) => {
    overviewAbort.current?.abort();
    const controller = new AbortController();
    overviewAbort.current = controller;
    if (refresh) setRefreshingScanner(true);
    else setOverviewLoading(true);
    try {
      const result = await api.overview(refresh, controller.signal);
      setOverview(result);
      setOverviewError(null);
    } catch (err) {
      if ((err as Error).name !== "AbortError") {
        setOverviewError(err as Error);
      }
    } finally {
      if (!controller.signal.aborted) {
        setOverviewLoading(false);
        setRefreshingScanner(false);
      }
    }
  }, []);

  useEffect(() => {
    api.health().then(setHealth).catch(() => setHealth(null));
    void loadOverview(false);
    const updateClock = () => setClock(new Date().toLocaleTimeString([], {
      hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false,
    }));
    updateClock();
    const clockTimer = window.setInterval(updateClock, 1000);
    // Cache-only overview re-read every 5 minutes while visible:
    // 0 provider credits, keeps ages/statuses honest.
    const refreshTimer = window.setInterval(() => {
      if (document.visibilityState === "visible") void loadOverview(false);
    }, 5 * 60 * 1000);
    return () => {
      window.clearInterval(clockTimer);
      window.clearInterval(refreshTimer);
      overviewAbort.current?.abort();
    };
  }, [loadOverview]);

  useEffect(() => {
    const controller = new AbortController();
    setAnalysisLoading(true);
    setAnalysisError(null);
    api.assetAnalysis(selected.symbol, selected.asset_class, timeframe,
      controller.signal)
      .then(result => {
        setAnalysis(result);
        // Analysis warms the server cache; re-read cache-only overview
        // so watchlist/opportunity cards reflect it (0 credits).
        void loadOverview(false);
      })
      .catch((err: Error) => {
        if (err.name !== "AbortError") {
          setAnalysis(null);
          setAnalysisError(err);
        }
      })
      .finally(() => {
        if (!controller.signal.aborted) setAnalysisLoading(false);
      });
    return () => controller.abort();
  }, [selected, timeframe, analysisNonce, loadOverview]);

  const selectOpportunity = useCallback((item: Opportunity) => {
    setSelected({
      symbol: item.symbol, asset_class: item.asset_class,
      display_name: item.display_name,
    });
    document.getElementById("analysis")
      ?.scrollIntoView({behavior: "smooth", block: "start"});
  }, []);

  const sectionProps: SectionProps = {
    overview,
    loading: overviewLoading,
    refreshing: refreshingScanner,
    error: overviewError,
    onRetry: () => void loadOverview(false),
    onRefreshScanner: () => void loadOverview(true),
    onSelect: selectOpportunity,
    selectedSymbol: selected.symbol,
  };

  const providerReady = Boolean(health?.provider_configured);
  const quota = overview?.quota || analysis?.quota
    || (analysisError instanceof ApiError ? analysisError.quota : null)
    || (overviewError instanceof ApiError ? overviewError.quota : null);
  const quotaExhausted = Boolean(quota?.exhausted)
    || (analysisError instanceof ApiError
      && analysisError.code === "QUOTA_EXHAUSTED");
  const scanStale = overview != null && overview.scan_age_seconds > 900;
  const watchBySymbol = useMemo(() => {
    const map = new Map<string, Opportunity>();
    overview?.watchlist.forEach(item => map.set(item.symbol, item));
    return map;
  }, [overview]);
  const sidebarItems = useMemo(() => initialWatchlist.map(item => ({
    ...item,
    display_name: watchBySymbol.get(item.symbol)?.display_name
      ?? item.display_name,
  })), [watchBySymbol]);

  return (
    <main className="shell">
      <aside className="sidebar">
        <div className="brand">
          <div className="brandMark"><Command size={19} /></div>
          <div><b>ATLAS</b><span>TRADING INTELLIGENCE</span></div>
        </div>
        <div className="sideLabel">WORKSPACE</div>
        <nav>
          {NAV.map(item => (
            <a key={item.href} className="navItem" href={item.href}>
              {item.icon} {item.label}
            </a>
          ))}
        </nav>
        <div className="sideLabel watchLabel">
          WATCHLIST <span>{sidebarItems.length}</span>
        </div>
        <div className="watchGroups">
          <div className="groupTitle">CRYPTO <span>24/7</span></div>
          {sidebarItems.filter(i => i.asset_class === "crypto").map(item => (
            <SidebarItem key={item.symbol} item={item}
              card={watchBySymbol.get(item.symbol)}
              selected={selected.symbol === item.symbol}
              onSelect={() => setSelected(item)} />
          ))}
          <div className="groupTitle stockTitle">US EQUITIES <span>NYSE / NASDAQ</span></div>
          {sidebarItems.filter(i => i.asset_class === "stock").map(item => (
            <SidebarItem key={item.symbol} item={item}
              card={watchBySymbol.get(item.symbol)}
              selected={selected.symbol === item.symbol}
              onSelect={() => setSelected(item)} />
          ))}
        </div>
        <div className="sidebarBottom">
          <div className="avatar">AT</div>
          <div>
            <b>Local workspace</b>
            <small>Research mode · No execution</small>
          </div>
        </div>
      </aside>

      <section className="mainArea">
        <header className="topbar">
          <div className="breadcrumb"><span>Workspace</span><b>/</b> Dashboard</div>
          <div className="topActions">
            <div className="marketStatus">
              <span className="pulse" />
              DATA {providerReady ? "CONNECTED" : "NOT CONFIGURED"}
            </div>
            <div className="topClock">
              <Clock3 size={14} />{clock || "--:--:--"} local
            </div>
          </div>
        </header>

        {/* Mobile anchor nav; the watchlist itself is the cards section
            below (never hidden on small screens). */}
        <nav className="mobileNav" aria-label="Dashboard sections">
          {NAV.map(item => (
            <a key={item.href} href={item.href}>{item.label}</a>
          ))}
        </nav>

        <div className="content">
          <div className="pageHeading">
            <div>
              <div className="eyebrow"><span /> MARKET INTELLIGENCE TERMINAL</div>
              <h1>Market dashboard</h1>
              <p>What&apos;s happening, where the setups are, and why WAIT — from cached verified data.</p>
            </div>
            <button className="terminalButton"
              onClick={() => void loadOverview(true)}
              disabled={refreshingScanner}
              title="Budgeted background scanner refresh (server-side run/daily caps)">
              <RefreshCw size={15} />
              {refreshingScanner ? "Refreshing scanner…" : "Refresh scanner (budgeted)"}
            </button>
          </div>

          <div className="notice">
            <ShieldCheck size={17} />
            <div>
              <b>Decision discipline is active</b>
              <span>BUY/SELL only when zone + confirmation + all WAIT gates + independent reviewer pass. Evidence score is not a win probability. No simulated prices or fabricated signals.</span>
            </div>
            <span className="noticeTag">PROTECTED</span>
          </div>

          {(quotaExhausted || scanStale || quota) && (
            <div className={`quotaBanner ${quotaExhausted ? "quotaExhausted" : scanStale ? "dataStale" : ""}`}
              role="status">
              <Database size={15} />
              <div>
                <b>{quotaExhausted ? "Market-data quota exhausted"
                  : scanStale ? "Scan data is stale" : "Data status"}</b>
                <span>
                  {overview && <>Last scan {formatTime(overview.last_scanned_at)}
                    {" "}({formatAge(overview.scan_age_seconds)}) ·{" "}
                    {overview.cache_only ? "cache-only, 0 credits" : `${overview.credits_spent} credits`} · </>}
                  {overview && <>scanner budget{" "}
                    {overview.scanner.budget.daily_used_credits}/
                    {overview.scanner.budget.daily_budget_credits} today · </>}
                  {quota && <>provider credits: {quota.credits_remaining_minute}/
                    {quota.credits_per_minute_limit} this minute ·{" "}
                    {quota.credits_remaining_day}/{quota.credits_per_day_limit} today</>}
                  {quotaExhausted && quota?.reset_at &&
                    <> · resets {formatTime(quota.reset_at)}</>}
                </span>
              </div>
              <button className="retryButton"
                onClick={() => void loadOverview(false)}
                disabled={overviewLoading}>
                <RefreshCw size={13} /> Re-read cache
              </button>
            </div>
          )}

          {overview && overviewError && (
            <div className="quotaBanner dataStale" role="alert">
              <Database size={15} />
              <div>
                <b>Overview refresh failed — showing last scan</b>
                <span>{overviewError.message} · last scan{" "}
                  {formatTime(overview.last_scanned_at)} ({formatAge(overview.scan_age_seconds)})</span>
              </div>
              <button className="retryButton"
                onClick={() => void loadOverview(false)}>
                <RefreshCw size={13} /> Retry
              </button>
            </div>
          )}

          <MarketOverviewSection {...sectionProps} />
          <AiOutlookSection {...sectionProps} />
          <TopOpportunitiesSection {...sectionProps} />
          <WatchlistSection {...sectionProps} />
          <AssetAnalysisSection
            selected={selected}
            timeframe={timeframe}
            onTimeframe={setTimeframe}
            analysis={analysis?.symbol === selected.symbol
              && analysis.interval === timeframe ? analysis : null}
            loading={analysisLoading}
            error={analysisError}
            onRetry={() => setAnalysisNonce(n => n + 1)}
          />
          <PerformanceSection />
          <NewsEventsSection overview={overview} />

          <section className="panel compactPanel dataHealth">
            <div className="panelHeader">
              <div>
                <div className="panelEyebrow">SYSTEM INTEGRITY</div>
                <h2>Data health</h2>
              </div>
              <Activity size={17} />
            </div>
            <div className="healthRows">
              <DataRow label="Backend API" value={health ? "ONLINE" : "UNREACHABLE"} />
              <DataRow label="Market provider"
                value={providerReady ? "CONFIGURED" : "MISSING KEY"} />
              <DataRow label="Provider credits today"
                value={quota ? `${quota.credits_used_day} / ${quota.credits_per_day_limit}` : "—"} />
              <DataRow label="Scanner budget today"
                value={overview
                  ? `${overview.scanner.budget.daily_used_credits} / ${overview.scanner.budget.daily_budget_credits}`
                  : "—"} />
              <DataRow label="Last provider update"
                value={quota?.last_successful_update
                  ? formatTime(quota.last_successful_update) : "—"} />
              <DataRow label="Price integrity" value="NO MOCK DATA" />
              <DataRow label="Order execution" value="DISABLED" />
            </div>
          </section>

          <footer>
            ATLAS TRADING INTELLIGENCE
            <span>BUILD 0.5.0 · RESEARCH ONLY · NOT FINANCIAL ADVICE</span>
          </footer>
        </div>
      </section>
    </main>
  );
}

function SidebarItem({item, card, selected, onSelect}: {
  item: WatchlistItem;
  card?: Opportunity;
  selected: boolean;
  onSelect: () => void;
}) {
  return (
    <button className={`watchItem ${selected ? "selected" : ""}`}
      onClick={onSelect}>
      <span className={`assetIcon ${item.asset_class === "crypto" ? "cryptoIcon" : "stockIcon"}`}>
        {item.symbol.slice(0, 1)}
      </span>
      <span className="assetName">
        {item.symbol}<small>{item.display_name}</small>
      </span>
      {card?.price != null ? (
        <span className="assetPrice"
          title={`Cached ${formatAge(card.price_age_seconds)} (${card.price_source ?? "cache"})`}>
          {formatPrice(card.price)}
          <small>{formatAge(card.price_age_seconds)}</small>
        </span>
      ) : (
        <span className="assetDash" title="Not cached yet — open the asset or refresh the scanner">—</span>
      )}
    </button>
  );
}
