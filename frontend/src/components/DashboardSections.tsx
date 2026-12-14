"use client";

/**
 * Phase 2 dashboard sections: Market Overview, AI Market Outlook,
 * Top Opportunities, Market Watchlist, News & Events.
 *
 * Every value comes from the cache-first /api/v1/overview payload.
 * Derived proxies are labelled as proxies; insufficient cached data
 * renders an explicit state with a budgeted-refresh action — no
 * fabricated values, no fake headlines.
 */

import { useCallback, useEffect, useState } from "react";
import {
  Activity, AlertTriangle, BrainCircuit, Database, Gauge, Newspaper,
  RefreshCw, Search, WalletCards,
} from "lucide-react";
import { api, type NewsPayload, type Opportunity, type Overview }
  from "@/lib/api";
import { formatAge, formatPct, formatPrice, formatTime } from "@/lib/format";

export type SectionProps = {
  overview: Overview | null;
  loading: boolean;
  refreshing: boolean;
  error: Error | null;
  onRetry: () => void;
  onRefreshScanner: () => void;
  onSelect: (item: Opportunity) => void;
  selectedSymbol: string;
};

export function statusClass(status: string): string {
  return "status-" + status.toLowerCase().replaceAll(" ", "-");
}

export function StatusChip({status}: {status: string}) {
  return <span className={`statusChip ${statusClass(status)}`}>{status}</span>;
}

function SectionShell({id, eyebrow, title, icon, children, meta}: {
  id: string; eyebrow: string; title: string;
  icon: React.ReactNode; children: React.ReactNode; meta?: React.ReactNode;
}) {
  return (
    <section className="panel dashboardSection" id={id}>
      <div className="panelHeader">
        <div>
          <div className="panelEyebrow">{eyebrow}</div>
          <h2>{title}</h2>
        </div>
        <div className="sectionMeta">{meta}{icon}</div>
      </div>
      {children}
    </section>
  );
}

function ScanMeta({overview}: {overview: Overview}) {
  const budget = overview.scanner.budget;
  const deferred = overview.scanner.refresh.deferred_reason;
  return (
    <span className="scanMeta" title={overview.scanner.ranking_note}>
      scanned {formatAge(overview.scan_age_seconds)} ·{" "}
      {overview.cache_only ? "cache-only · 0 credits"
        : `${overview.credits_spent} credits`} · scanner budget{" "}
      {budget.daily_used_credits}/{budget.daily_budget_credits} today
      {deferred && <> · refresh deferred: {deferred.replaceAll("_", " ")}</>}
    </span>
  );
}

function SectionState({props, emptyText}: {
  props: SectionProps; emptyText: string;
}) {
  if (props.loading && !props.overview) {
    return (
      <div className="sectionEmpty">
        <div className="loader" />
        <b>Loading cached market data</b>
        <span>Cache-first request — no provider credits spent.</span>
      </div>
    );
  }
  if (props.error && !props.overview) {
    return (
      <div className="sectionEmpty errorState">
        <AlertTriangle size={22} />
        <b>Overview unavailable</b>
        <span>{props.error.message}</span>
        <button className="retryButton" onClick={props.onRetry}>
          <RefreshCw size={13} /> Retry
        </button>
      </div>
    );
  }
  if (!props.overview) {
    return (
      <div className="sectionEmpty">
        <Database size={22} /><b>No overview yet</b><span>{emptyText}</span>
      </div>
    );
  }
  return null;
}

function InsufficientNote({props}: {props: SectionProps}) {
  const overview = props.overview;
  if (!overview?.insufficient_data) return null;
  return (
    <div className="insufficientNote" role="status">
      <Database size={15} />
      <div>
        <b>Insufficient cached data</b>
        <span>
          Missing core data for {overview.missing_assets.join(", ") || "—"}.
          Values below cover only assets with cached data; nothing is
          estimated. Warm the cache with the budgeted scanner refresh
          (background priority, max {overview.scanner.budget.run_budget_credits}{" "}
          credits/run, {overview.scanner.budget.daily_budget_credits}/day).
        </span>
      </div>
      <button className="retryButton" onClick={props.onRefreshScanner}
        disabled={props.refreshing}>
        <RefreshCw size={13} /> {props.refreshing ? "Refreshing…" : "Refresh scanner"}
      </button>
    </div>
  );
}

/* ---------------- Market Overview ---------------- */

export function MarketOverviewSection(props: SectionProps) {
  const overview = props.overview;
  const market = overview?.market_overview;
  return (
    <SectionShell id="overview" eyebrow="MARKET OVERVIEW · CACHED DATA"
      title="Market overview" icon={<Activity size={17} />}
      meta={overview && <ScanMeta overview={overview} />}>
      <SectionState props={props} emptyText="Overview loads from server cache." />
      {overview && market && (
        <>
          <InsufficientNote props={props} />
          <div className="metricGrid overviewGrid">
            <div className="metricCard">
              <div className="metricTop"><span>CRYPTO BREADTH (PROXY)</span><i><WalletCards size={15} /></i></div>
              <b className={`bias-${market.crypto_sentiment_proxy.breadth_label === "mixed/neutral" ? "neutral" : market.crypto_sentiment_proxy.breadth_label}`}>
                {market.crypto_sentiment_proxy.breadth_label}
              </b>
              <small>
                {market.crypto_sentiment_proxy.bullish} bullish /{" "}
                {market.crypto_sentiment_proxy.bearish} bearish /{" "}
                {market.crypto_sentiment_proxy.neutral} neutral of{" "}
                {market.crypto_sentiment_proxy.available} with data · BTC HTF{" "}
                {market.crypto_sentiment_proxy.btc_htf_bias ?? "—"}
              </small>
              <small className="proxyNote">{market.crypto_sentiment_proxy.label}</small>
            </div>
            <div className="metricCard">
              <div className="metricTop"><span>STOCK DIRECTION</span><i><Activity size={15} /></i></div>
              <b className={`bias-${market.stock_direction.breadth_label === "mixed/neutral" ? "neutral" : market.stock_direction.breadth_label}`}>
                {market.stock_direction.breadth_label}
              </b>
              <small>
                {market.stock_direction.bullish} bullish /{" "}
                {market.stock_direction.bearish} bearish /{" "}
                {market.stock_direction.neutral} neutral of{" "}
                {market.stock_direction.available} with data · QQQ HTF{" "}
                {market.stock_direction.qqq_htf_bias ?? "—"}
              </small>
              <small className="proxyNote">{market.stock_direction.label}</small>
            </div>
            <div className="metricCard">
              <div className="metricTop"><span>INDEX PROXY · QQQ</span><i><Gauge size={15} /></i></div>
              <b className={(market.major_index_proxy.percent_change ?? 0) >= 0 ? "pctUp" : "pctDown"}>
                {formatPct(market.major_index_proxy.percent_change)}
              </b>
              <small>
                {market.major_index_proxy.price != null
                  ? formatPrice(market.major_index_proxy.price) : "—"} ·{" "}
                {market.major_index_proxy.percent_change_window ?? "no cached data"}
              </small>
              <small className="proxyNote">{market.major_index_proxy.label}</small>
            </div>
            <div className="metricCard">
              <div className="metricTop"><span>VOLATILITY CONDITIONS</span><i><Gauge size={15} /></i></div>
              <b>{market.volatility.regime ?? "—"}</b>
              <small>
                avg ATR {market.volatility.avg_atr_pct != null
                  ? `${market.volatility.avg_atr_pct.toFixed(3)}%` : "—"} ·
                avg ATR percentile {market.volatility.avg_atr_percentile ?? "—"} ·{" "}
                {market.volatility.assets_included} assets
              </small>
              <small className="proxyNote">{market.volatility.label}</small>
            </div>
          </div>
        </>
      )}
    </SectionShell>
  );
}

/* ---------------- AI Market Outlook ---------------- */

export function AiOutlookSection(props: SectionProps) {
  const overview = props.overview;
  const outlook = overview?.ai_outlook;
  return (
    <SectionShell id="outlook" eyebrow="AI MARKET OUTLOOK · RULE-BASED SYNTHESIS"
      title="AI market outlook" icon={<BrainCircuit size={17} />}
      meta={overview && <ScanMeta overview={overview} />}>
      <SectionState props={props} emptyText="Outlook derives from cached breadth + HTF." />
      {overview && outlook && (
        outlook.state === "insufficient_data" ? (
          <>
            <InsufficientNote props={props} />
            <div className="sectionEmpty">
              <BrainCircuit size={22} />
              <b>Outlook unavailable — insufficient cached data</b>
              <span>{outlook.reasons.join(" ")}</span>
            </div>
          </>
        ) : (
          <div className="outlookGrid">
            <div className="outlookHead">
              <span className={`outlookBias bias-${outlook.overall_bias}`}>
                {outlook.overall_bias.toUpperCase()}
              </span>
              <span className="outlookScore">
                score {outlook.bias_score ?? "—"} / 100
              </span>
              <small>{outlook.bias_score_note}</small>
              <div className="outlookStats">
                <span>Trend <b>{outlook.trend_strength?.label ?? "—"}</b>
                  {outlook.trend_strength?.avg_adx != null &&
                    <> (avg ADX {outlook.trend_strength.avg_adx})</>}</span>
                <span>Momentum <b>{outlook.momentum?.label ?? "—"}</b>
                  {outlook.momentum?.avg_rsi != null &&
                    <> (avg RSI {outlook.momentum.avg_rsi})</>}</span>
                {outlook.structure_summary && (
                  <span>Setups <b>
                    {outlook.structure_summary.confirmed_setups} confirmed ·{" "}
                    {outlook.structure_summary.waiting_for_confirmation} waiting ·{" "}
                    {outlook.structure_summary.developing} developing
                  </b></span>
                )}
              </div>
            </div>
            <div className="outlookDetail">
              <h3>Why</h3>
              <ul>{outlook.reasons.map((reason, i) => <li key={i}>{reason}</li>)}</ul>
              {outlook.liquidity_conditions && (
                <p>
                  <b>Liquidity:</b>{" "}
                  BTC buy-side {fmtLevel(outlook.liquidity_conditions.BTC?.nearest_buy_side)} /
                  sell-side {fmtLevel(outlook.liquidity_conditions.BTC?.nearest_sell_side)} ·{" "}
                  QQQ buy-side {fmtLevel(outlook.liquidity_conditions.QQQ?.nearest_buy_side)} /
                  sell-side {fmtLevel(outlook.liquidity_conditions.QQQ?.nearest_sell_side)}
                  <small> ({outlook.liquidity_conditions.label})</small>
                </p>
              )}
              {outlook.key_support_resistance && (
                <p>
                  <b>Key S/R:</b>{" "}
                  BTC {fmtLevels(outlook.key_support_resistance.BTC)} ·{" "}
                  QQQ {fmtLevels(outlook.key_support_resistance.QQQ)}
                </p>
              )}
            </div>
          </div>
        )
      )}
    </SectionShell>
  );
}

function fmtLevel(value: number | null | undefined): string {
  return value != null ? formatPrice(value) : "—";
}

function fmtLevels(levels?: {
  above?: { price: number; kind: string }[];
  below?: { price: number; kind: string }[];
} | null): string {
  if (!levels) return "—";
  const above = levels.above?.[0];
  const below = levels.below?.[0];
  return `resistance ${above ? formatPrice(above.price) : "—"} / ` +
    `support ${below ? formatPrice(below.price) : "—"}`;
}

/* ---------------- Top Opportunities ---------------- */

export function TopOpportunitiesSection(props: SectionProps) {
  const overview = props.overview;
  const top = overview?.top_opportunities ?? [];
  return (
    <SectionShell id="opportunities"
      eyebrow="TOP OPPORTUNITIES · BUDGETED SCANNER"
      title="Top opportunities" icon={<Search size={17} />}
      meta={overview && <ScanMeta overview={overview} />}>
      <SectionState props={props} emptyText="Scanner reads cached analysis only." />
      {overview && (
        <>
          <InsufficientNote props={props} />
          {top.length === 0 ? (
            <div className="sectionEmpty">
              <Search size={22} />
              <b>No confirmed, waiting or developing setups</b>
              <span>
                All scanned assets are WAIT / NO OPPORTUNITY or invalidated
                on current cached data. That is shown honestly — the
                scanner does not manufacture setups.
              </span>
              <button className="retryButton" onClick={props.onRefreshScanner}
                disabled={props.refreshing}>
                <RefreshCw size={13} />
                {props.refreshing ? "Refreshing…" : "Refresh scanner (budgeted)"}
              </button>
            </div>
          ) : (
            <div className="opportunityList">
              {top.map(item => (
                <button key={item.symbol}
                  className={`opportunityRow ${props.selectedSymbol === item.symbol ? "selected" : ""}`}
                  onClick={() => props.onSelect(item)}>
                  <span className="oppRank">#{item.rank ?? "—"}</span>
                  <span className="oppSymbol">
                    {item.symbol}
                    <small>{item.display_name} · {item.timeframes.join("/")}</small>
                  </span>
                  <StatusChip status={item.status} />
                  <span className={`decisionChip decision-${item.decision.toLowerCase()}`}>
                    {item.decision}
                  </span>
                  <span className="oppDetail">
                    <b className={`bias-${item.bias}`}>{item.bias}</b> ·{" "}
                    {item.setup_type.replaceAll("_", " ")} · evidence{" "}
                    {item.evidence_score}/100
                    {item.net_rr_tp1 != null && <> · net R:R {item.net_rr_tp1}</>}
                    {item.news_risk?.level === "high" &&
                      <> · <b className="newsRiskFlag">NEWS RISK HIGH</b></>}
                    <small>{item.status_reason}</small>
                  </span>
                  <span className="oppZone">
                    {item.entry_zone
                      ? <>zone {formatPrice(item.entry_zone.low)}–{formatPrice(item.entry_zone.high)}
                          <small>SL {item.stop_loss != null ? formatPrice(item.stop_loss) : "—"} ·
                            TP1 {item.take_profit_1 ? formatPrice(item.take_profit_1.price) : "—"}</small></>
                      : <>no entry zone<small>{item.data_state} data</small></>}
                  </span>
                  <span className="oppFresh">
                    {item.data_state} · cache {formatAge(item.cache_age_seconds)}
                    <small>scanned {formatTime(item.last_scanned_at)}</small>
                  </span>
                </button>
              ))}
            </div>
          )}
          <div className="sectionFoot">
            <span>{overview.scanner.ranking_note}</span>
            <button className="retryButton" onClick={props.onRefreshScanner}
              disabled={props.refreshing}>
              <RefreshCw size={13} />
              {props.refreshing ? "Refreshing…" : "Refresh scanner (budgeted)"}
            </button>
          </div>
        </>
      )}
    </SectionShell>
  );
}

/* ---------------- Watchlist cards ---------------- */

export function WatchlistSection(props: SectionProps) {
  const overview = props.overview;
  const cards = overview?.watchlist ?? [];
  return (
    <SectionShell id="watchlist" eyebrow="MARKET WATCHLIST · CLICK TO ANALYSE"
      title="Market watchlist" icon={<WalletCards size={17} />}
      meta={overview && <ScanMeta overview={overview} />}>
      <SectionState props={props} emptyText="Watchlist cards come from the overview payload." />
      {overview && (
        <>
          <InsufficientNote props={props} />
          <div className="watchlistGrid">
            {cards.map(item => (
              <button key={item.symbol}
                className={`watchCard ${props.selectedSymbol === item.symbol ? "selected" : ""}`}
                onClick={() => props.onSelect(item)}
                aria-label={`Analyse ${item.symbol}`}>
                <span className="watchCardHead">
                  <b>{item.symbol}</b>
                  <span className={`biasChip bias-${item.bias}`}>{item.bias}</span>
                </span>
                <small className="watchName">{item.display_name}</small>
                <span className="watchPrice">
                  {item.price != null ? formatPrice(item.price) : "—"}
                  <small>
                    {item.price != null
                      ? `${item.price_source ?? "cache"} · ${formatAge(item.price_age_seconds)}`
                      : "not cached yet"}
                  </small>
                </span>
                <span className={`watchPct ${(item.percent_change ?? 0) >= 0 ? "pctUp" : "pctDown"}`}>
                  {formatPct(item.percent_change)}
                  <small>{item.percent_change_window ?? ""}</small>
                </span>
                <span className="watchCardFoot">
                  <StatusChip status={item.status} />
                  <small>evidence {item.evidence_score}/100 · {item.data_state}</small>
                </span>
              </button>
            ))}
          </div>
        </>
      )}
    </SectionShell>
  );
}

/* ---------------- News & Events (Phase 3: free public RSS) ---------------- */

export function NewsEventsSection({overview}: {overview: Overview | null}) {
  const [news, setNews] = useState<NewsPayload | null>(
    overview?.news_events ?? null);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState<Error | null>(null);

  const load = useCallback(async (refresh: boolean) => {
    if (refresh) setRefreshing(true);
    try {
      // Cache-first server-side (per-feed TTL); refresh refetches RSS.
      // Either way: 0 Twelve Data credits.
      setNews(await api.news(refresh));
      setError(null);
    } catch (err) {
      setError(err as Error);
    } finally {
      setRefreshing(false);
    }
  }, []);

  useEffect(() => { void load(false); }, [load]);
  useEffect(() => {
    if (overview?.news_events && !news) setNews(overview.news_events);
  }, [overview, news]);

  return (
    <SectionShell id="news"
      eyebrow="NEWS & EVENTS · FREE PUBLIC RSS · 0 PROVIDER CREDITS"
      title="News & events" icon={<Newspaper size={17} />}
      meta={news && (
        <span className="scanMeta">
          status {news.status} · gate window {news.gate_window_hours ?? 2}h
        </span>
      )}>
      {error && !news ? (
        <div className="sectionEmpty errorState">
          <AlertTriangle size={22} />
          <b>News unavailable</b>
          <span>{error.message}</span>
          <button className="retryButton" onClick={() => void load(false)}>
            <RefreshCw size={13} /> Retry
          </button>
        </div>
      ) : !news ? (
        <div className="sectionEmpty">
          <div className="loader" />
          <b>Loading news feeds</b>
          <span>Free public RSS, cached server-side.</span>
        </div>
      ) : (
        <>
          <div className="memoryNote" role="status">
            <Newspaper size={14} /> {news.note}
            <button className="retryButton" disabled={refreshing}
              onClick={() => void load(true)}>
              <RefreshCw size={13} />
              {refreshing ? "Refreshing…" : "Refresh feeds"}
            </button>
          </div>
          {news.items.length === 0 ? (
            <div className="sectionEmpty">
              <Newspaper size={22} />
              <b>No headlines available</b>
              <span>
                Feeds are {news.status}; nothing is fabricated to fill
                this section.
              </span>
            </div>
          ) : (
            <div className="newsList">
              {news.items.slice(0, 20).map((item, i) => (
                <article className="newsItem" key={i}>
                  <div className="newsHead">
                    <span className={`newsChip class-${item.classification}`}>
                      {item.classification}
                    </span>
                    {item.high_impact && (
                      <span className="newsChip highImpact">high impact</span>
                    )}
                    <span className="newsMeta">
                      {item.source}
                      {item.published_at &&
                        <> · {formatTime(item.published_at)}</>}
                      {" "}· relevance {item.relevance_score}
                    </span>
                  </div>
                  <b>
                    {item.url
                      ? <a href={item.url} target="_blank" rel="noreferrer">
                          {item.title}
                        </a>
                      : item.title}
                  </b>
                  <small>
                    {item.affected_assets.length > 0 &&
                      <>Affects {item.affected_assets.join(", ")} · </>}
                    {item.macro_tags.length > 0 &&
                      <>Macro: {item.macro_tags.join(", ")} · </>}
                    {item.classification_reason}
                  </small>
                </article>
              ))}
            </div>
          )}
          <div className="newsFeeds">
            {news.feeds.map(feed => (
              <span key={feed.url}
                className={`freshChip status-${feed.status === "ok"
                  ? "live" : feed.status === "stale" ? "delayed" : "stale"}`}
                title={feed.error ?? feed.url}>
                {feed.name}: {feed.status} · {feed.item_count} items
                {feed.age_seconds != null &&
                  <> · {formatAge(feed.age_seconds)}</>}
                {feed.cache_hit ? " · cache" : ""}
              </span>
            ))}
          </div>
          <div className="memoryNote" role="status">
            <b>Calendar:</b> {news.events.note}
            {news.events.items.length > 0 && (
              <span>
                {news.events.items.map((event, i) => (
                  <span key={i}>
                    {" "}{event.title} — {formatTime(event.starts_at)}
                    {event.affected_assets.length > 0 &&
                      ` (${event.affected_assets.join(", ")})`}
                    {" "}[{event.classification}: {event.source}];
                  </span>
                ))}
              </span>
            )}
          </div>
        </>
      )}
    </SectionShell>
  );
}
