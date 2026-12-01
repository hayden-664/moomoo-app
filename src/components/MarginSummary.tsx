import type { Margin } from "@/lib/types"
import { fmt } from "./Money"

/** moomoo's own label, coloured only by what the broker says. */
const RISK_TONE: Record<string, string> = {
  ABSOLUTE_SAFE: "bg-pos/15 text-pos",
  SAFE: "bg-pos/15 text-pos",
  WARNING: "bg-accent/15 text-accent",
  DANGER: "bg-neg/15 text-neg",
  OPT_DANGER: "bg-neg/15 text-neg",
}

const RISK_LABEL: Record<string, string> = {
  ABSOLUTE_SAFE: "Absolute safe",
  SAFE: "Safe",
  WARNING: "Warning",
  DANGER: "Danger",
  OPT_DANGER: "Danger · options",
}

function Figure({
  label,
  value,
  note,
}: {
  label: string
  value: string
  note?: string
}) {
  return (
    <div className="min-w-0">
      <div className="text-xs text-muted">{label}</div>
      <div className="tnum text-base">{value}</div>
      {note && <div className="text-[11px] text-muted">{note}</div>}
    </div>
  )
}

const pctOf = (v: number | null) => (v == null ? "—" : `${v.toFixed(1)}%`)

/**
 * Margin state as the broker reports it, plus a few ratios derived from it.
 * The derived ones (excess liquidity, cushion, leverage) are this app's
 * arithmetic over broker figures, so they carry a label saying so.
 */
export default function MarginSummary({
  margin: m,
  base,
}: {
  margin: Margin
  base: string
}) {
  const ccy = m.currency ?? base
  const d = m.derived
  const risk = m.risk_level

  // Bar: equity on a 0..equity scale, with the margin requirements marked.
  const scale = m.equity && m.equity > 0 ? m.equity : null
  const at = (v: number | null) =>
    scale && v != null ? Math.min(100, Math.max(0, (v / scale) * 100)) : null
  const maint = at(m.maintenance_margin)
  const init = at(m.initial_margin)

  return (
    <section className="space-y-3 rounded-lg border border-border bg-surface px-4 py-3 text-sm">
      <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
        <span className="font-medium">Margin</span>
        {risk ? (
          <span
            className={`rounded px-1.5 py-px text-[11px] font-medium ${RISK_TONE[risk] ?? "bg-border/60"}`}
            title={`Broker risk level${m.risk_status ? ` · ${m.risk_status}` : ""}`}
          >
            {RISK_LABEL[risk] ?? risk}
          </span>
        ) : (
          // Some accounts get only the numeric status, not the named level.
          m.risk_status && (
            <span
              className="rounded bg-border/60 px-1.5 py-px text-[11px] font-medium"
              title="Broker risk status, as moomoo reports it"
            >
              Risk {m.risk_status.replace("LEVEL", "level ")}
            </span>
          )
        )}
        <span className="text-xs text-muted">
          {m.using_margin
            ? `Borrowing ${fmt(m.borrowed, ccy)}`
            : "No borrowed cash"}
        </span>
      </div>

      <div className="grid grid-cols-2 gap-4 sm:grid-cols-3 lg:grid-cols-6">
        <Figure label="Equity" value={fmt(m.equity, ccy)} />
        <Figure
          label="Initial margin"
          value={fmt(m.initial_margin, ccy)}
          note={pctOf(d.initial_margin_pct) + " of equity"}
        />
        <Figure
          label="Maintenance margin"
          value={fmt(m.maintenance_margin, ccy)}
          note={pctOf(d.maintenance_margin_pct) + " of equity"}
        />
        <Figure
          label="Excess liquidity"
          value={fmt(d.excess_liquidity, ccy)}
          note={`Cushion ${pctOf(d.cushion_pct)} · derived`}
        />
        <Figure
          label="Leverage"
          value={d.leverage == null ? "—" : `${d.leverage.toFixed(2)}×`}
          note="Gross exposure ÷ equity · derived"
        />
        <Figure label="Buying power" value={fmt(m.buying_power, ccy)} />
      </div>

      {scale && maint != null && (
        <div className="space-y-1">
          <div
            className="relative h-2 overflow-hidden rounded-full bg-pos/25"
            role="img"
            aria-label={`Maintenance margin is ${pctOf(d.maintenance_margin_pct)} of equity; initial margin is ${pctOf(d.initial_margin_pct)}`}
          >
            <div
              className="absolute inset-y-0 left-0 bg-neg/50"
              style={{ width: `${maint}%` }}
            />
            {init != null && (
              <div
                className="absolute inset-y-0 w-0.5 bg-foreground/70"
                style={{ left: `calc(${init}% - 1px)` }}
              />
            )}
          </div>
          <div className="flex flex-wrap gap-x-4 text-[11px] text-muted">
            <span>
              <span className="mr-1 inline-block size-2 rounded-sm bg-neg/50 align-middle" />
              Maintenance requirement
            </span>
            {init != null && (
              <span>
                <span className="mr-1 inline-block h-2 w-0.5 bg-foreground/70 align-middle" />
                Initial requirement
              </span>
            )}
            <span>
              <span className="mr-1 inline-block size-2 rounded-sm bg-pos/25 align-middle" />
              Excess over maintenance
            </span>
          </div>
        </div>
      )}

      <details className="text-xs text-muted">
        <summary className="cursor-pointer select-none hover:text-foreground">
          How these numbers are built
        </summary>
        <div className="mt-2 space-y-1.5 leading-relaxed">
          <p>
            <strong className="text-foreground">Broker-reported:</strong> equity
            (total assets), initial, maintenance and margin-call margin, risk
            level, borrowed cash and buying power, all converted by moomoo into{" "}
            {ccy}.
            {m.margin_call_margin != null &&
              ` Margin-call margin: ${fmt(m.margin_call_margin, ccy)}.`}
            {m.short_buying_power != null &&
              ` Short buying power: ${fmt(m.short_buying_power, ccy)}.`}
            {m.net_cash_power != null &&
              ` Cash buying power (no borrowing): ${fmt(m.net_cash_power, ccy)}.`}
          </p>
          <p>
            <strong className="text-foreground">Derived here:</strong> excess
            liquidity is equity minus maintenance margin; cushion is that as a
            share of equity; leverage is long plus short market value (
            {fmt(d.gross_exposure, ccy)}) divided by equity.
          </p>
        </div>
      </details>
    </section>
  )
}
