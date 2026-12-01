export type Position = {
  code: string
  stock_name: string
  qty: number
  can_sell_qty: number
  /**
   * DILUTED cost — realized P&L subtracted from the basis, so it can sit below
   * what was paid, or go negative. Prefer `average_cost` for display.
   */
  cost_price: number | null
  /** False when the broker cannot establish a basis; `cost_price` is then junk. */
  cost_price_valid: boolean | null
  /** Average price actually paid. What moomoo's own app shows. */
  average_cost: number | null
  diluted_cost: number | null
  nominal_price: number | null
  market_val: number | null
  pl_val: number | null
  pl_val_valid: boolean | null
  pl_ratio: number | null
  today_pl_val: number | null
  unrealized_pl: number | null
  realized_pl: number | null
  position_side: string | null
  position_market: string | null
  /** Denomination moomoo reports for this row; not always the account currency. */
  currency: string | null
}

export type OpenPnl = {
  currency: string
  open_unrealized: number
  open_realized: number
  /** Same figure, broken out per symbol — what `partial.broker_symbols` is decided from. */
  open_realized_by_symbol: Record<string, number>
  today: number
  market_value: number
  cost_basis: number
  position_count: number
  /**
   * Rows the broker still returns at qty 0 after an outright sale, until it
   * drops them. Excluded from `position_count`, so this is the difference
   * between it and the number of rows in the positions table.
   */
  flat_count: number
}

export type ClosedPnl = {
  currency: string
  closed_realized: number
  by_symbol: Record<string, number>
  /** Derived by FIFO-matching deal history, not reported by the broker. */
  approximate: true
  excludes: string[]
  /**
   * Symbols sold out entirely whose lingering qty-0 position row still carried
   * a broker `realized_pl`. That figure is ignored in favour of the
   * reconstruction here — counting both booked the same exit twice.
   */
  superseded_broker: string[]
}

/** Banked by selling part of a holding you still own. Derived, like ClosedPnl. */
export type PartialPnl = {
  currency: string
  /** Pure FIFO reconstruction — not what necessarily went into `net`. */
  partial_realized: number
  by_symbol: Record<string, number>
  approximate: true
  excludes: string[]
  /**
   * Symbols where the broker's own `realized_pl` (not this reconstruction)
   * was used for that symbol's contribution to `net` — decided per symbol,
   * since the broker only starts reporting a figure once that specific
   * position has been partially sold.
   */
  broker_symbols: string[]
}

/** Every P&L figure for one settlement currency. Never mixed with another. */
export type CurrencyPnl = {
  currency: string
  net: number
  /** Everything cashed out: closed round-trips plus partial sells. */
  total_realized: number
  open: OpenPnl
  closed: ClosedPnl
  partial: PartialPnl
  position_count: number
}

/** How foreign figures were folded into the reporting currency. */
export type Conversion = {
  base: string
  /** Value of one unit of each currency in `base`; base itself is 1. */
  rates: Record<string, number>
  /** Non-base currencies actually converted and included in the totals. */
  converted_from: string[]
  /** Currencies with no available rate — excluded from the totals, not zeroed. */
  unconverted: string[]
  /** Human-readable provenance of the rate, rendered directly in the UI. */
  source: string
  note: string
}

/**
 * Whether deal history could be read. When it could not (usually moomoo's
 * 10-per-30s rate limit), every figure derived from deals is missing rather
 * than zero — realized shows only the broker's figure for positions still held.
 */
export type DealHistoryStatus = {
  available: boolean
  error: string | null
}

export type Pnl = Omit<CurrencyPnl, "currency"> & {
  /** Reporting currency. The top-level figures are everything converted into it. */
  base: string
  /** Every currency with money in it, base included. */
  currencies: string[]
  /** True when >1 currency is present. The totals are converted either way. */
  mixed_currency: boolean
  /** The same figures per currency, unconverted. */
  by_currency: Record<string, CurrencyPnl>
  conversion: Conversion
  window: {
    start: string
    end: string
    days: number
    deals: number
    /** Deals are matched from here even when reporting starts later. */
    matched_from: string
  }
  /** Open positions the broker reported, including any left unconverted. */
  total_position_count: number
  deal_history: DealHistoryStatus
}

/** One currency's balances, exactly as the broker holds them — unconverted. */
export type CurrencyBalance = {
  currency: string
  cash: number | null
  assets: number | null
  avl_withdrawal_cash: number | null
  net_cash_power: number | null
  /** 1 unit of this currency in base. Null when the rate is not solvable. */
  rate_to_base: number | null
  assets_in_base: number | null
}

export type CurrencySplit = {
  base: string
  by_currency: Record<string, CurrencyBalance>
  /** Read back out of the broker's own conversion, not quoted directly. */
  implied_fx: Record<string, number>
  /** Account fields that arrive already converted into `base`. */
  converted_fields: string[]
}

export type Account = {
  total_assets: number | null
  securities_assets: number | null
  market_val: number | null
  us_cash: number | null
  cash: number | null
  frozen_cash: number | null
  avl_withdrawal_cash: number | null
  power: number | null
  risk_status: string | null
  /** Reporting currency the totals above were converted into. */
  currency: string | null
  currency_split: CurrencySplit
  margin: Margin
}

/** Broker-reported margin fields, in the account's reporting currency. */
export type Margin = {
  currency: string | null
  /** moomoo's own risk label: SAFE, WARNING, DANGER, ABSOLUTE_SAFE, OPT_DANGER. */
  risk_level: string | null
  risk_status: string | null
  equity: number | null
  cash: number | null
  /** Debt to the broker, or the negative cash balance when that field is absent. */
  borrowed: number | null
  initial_margin: number | null
  maintenance_margin: number | null
  margin_call_margin: number | null
  buying_power: number | null
  short_buying_power: number | null
  net_cash_power: number | null
  available_funds: number | null
  long_mv: number | null
  short_mv: number | null
  using_margin: boolean
  /** Computed by the sidecar from the fields above — not broker-reported. */
  derived: {
    excess_liquidity: number | null
    cushion_pct: number | null
    initial_margin_pct: number | null
    maintenance_margin_pct: number | null
    leverage: number | null
    gross_exposure: number | null
  }
}

export type OptionCandidate = {
  code: string
  option_type: "CALL" | "PUT"
  strike_price: number
  expiry: string | null
  dte: number | null
  delta: number | null
  gamma: number | null
  theta: number | null
  vega: number | null
  iv: number | null
  open_interest: number | null
  volume: number | null
  bid: number | null
  ask: number | null
  mid: number | null
  cost: number | null
  breakeven: number | null
  required_move_pct: number | null
  spread_pct: number | null
  characterisation: string
}

export type ScreenResult = {
  underlying: string
  spot: number | null
  count: number
  candidates: OptionCandidate[]
  filters: Record<string, unknown>
}

export type Health = {
  opend: "connected" | "error" | "unreachable"
  market?: string
  telegram?: boolean
  read_only?: boolean
  error?: string
}

export type Permissions = {
  markets: Record<string, { stock: string | null; option: string | null }>
  options_enabled: string[]
  /** Markets whose stock quotes are entitled. MY is "NO" on this account. */
  stocks_enabled: string[]
}

export type DividendEvent = {
  code: string
  ex_date: string
  payable_date: string | null
  per_share: number
  currency: string
  shares: number
  amount: number
  status: "paid" | "pending"
  /** Already inside net P&L via the broker's realized_pl on the current holding. */
  in_net: boolean
}

/**
 * Dividends ESTIMATED from moomoo's per-share history x shares held at each
 * ex-date. Gross of withholding tax. Only `paid_not_in_net` is missing from
 * net P&L — `paid_in_net` is already there, so never add `paid` to net.
 */
export type Dividends = {
  base: string
  window: { start: string; end: string }
  paid: number
  paid_in_net: number
  paid_not_in_net: number
  pending: number
  approximate: true
  derived: true
  basis: string
  excludes: string[]
  by_currency: Record<
    string,
    {
      currency: string
      paid: number
      paid_in_net: number
      paid_not_in_net: number
      pending: number
      by_symbol: Record<string, number>
    }
  >
  events: DividendEvent[]
  upcoming: {
    code: string
    ex_date: string
    payable_date: string | null
    per_share: number
    currency: string
    shares_now: number
    amount_if_held: number
  }[]
  unparsed: { code: string; ex_date: string | null; statement: string | null }[]
  unreconciled: string[]
  /** code -> why its history could not be read (MY entitlement, rate limit). */
  unavailable: Record<string, string>
  deal_history: DealHistoryStatus
  conversion: {
    base: string
    rates: Record<string, number>
    converted_from: string[]
    unconverted: string[]
    source: string
    note: string
  }
}

export type Bar = {
  time: string
  open: number
  high: number
  low: number
  close: number
  volume: number
}

export type Candles = {
  code: string
  ktype: string
  /** Whether this response came from the local bar cache or the moomoo API. */
  source: "cache" | "api"
  bars: Bar[]
}

/** One day's fills for a symbol, merged per side at the weighted price. */
export type Fill = {
  time: string
  side: "BUY" | "SELL"
  qty: number
  price: number | null
}

export type Quota = {
  kline: { used: number; remain: number; symbols: string[] }
  subscription: {
    used: number | null
    remain: number | null
    option_used: number | null
    option_remain: number | null
  } | null
}
