# Hourly Solana Trading Bot (Dec 22)

[![make.fun bounty](https://make.fun/badge/u-anhtan7d123-hourly-solana-trading-c7512e04.svg)](https://make.fun/bounty/u-anhtan7d123-hourly-solana-trading-c7512e04)
[![rank](https://make.fun/badge/u-anhtan7d123-hourly-solana-trading-c7512e04/adithyafarhan182-bot/hourly-solana-bot-dec22/rank.svg)](https://make.fun/bounty/u-anhtan7d123-hourly-solana-trading-c7512e04)
[![reward](https://make.fun/badge/u-anhtan7d123-hourly-solana-trading-c7512e04/adithyafarhan182-bot/hourly-solana-bot-dec22/reward.svg)](https://make.fun/bounty/u-anhtan7d123-hourly-solana-trading-c7512e04)

A deterministic, long-only paper-trading bot for the make.fun
[Hourly Solana Trading Bot Challenge (Dec 22)](https://make.fun/bounty/u-anhtan7d123-hourly-solana-trading-c7512e04),
scored on hourly bars of FARTCOIN, JITOSOL, POPCAT, RAY, SOL, WETH and WIF
under the house `solana-bars-1h` replay. It trades no real money and touches
no wallet: `main.py` only speaks the `agent-fun/bars-replay/v1` line protocol
on stdin/stdout, using nothing outside the Python standard library.

## Strategy

- **Score** each symbol by volatility-adjusted 18h momentum plus an
  EMA(6)/EMA(18) trend term.
- **Regime filter:** enter only when the cross-sectional median 18h return is
  positive, so the bot sits mostly in cash through broad downtrends instead
  of bleeding alongside buy-and-hold.
- **Sizing:** at most four positions, each capped at 24% of equity, with
  total exposure scaled by regime strength (80% in a barely-positive tape,
  up to 96% in a strong one).
- **Slow exits:** leave only when the EMA trend breaks by a buffer after a
  minimum hold, or a volatility-scaled trailing stop (at least 4.5% below
  the peak close since entry) triggers — avoiding hourly whipsaw churn that
  fees and slippage punish. Stopped symbols cool down for eight bars.
- **Guardrail safeguard:** if almost no trades have happened late in the
  window, tiny probe positions keep the entry inside the house
  minimum-trade rule.

The parameters were chosen for robustness across rolling 72-hour slices of
the dev window (and its mirror image), not fitted to any single window.

## Run

The grader runs `python3 main.py` and feeds it hello/batch lines; it replies
with one JSON line per batch. No configuration, no network, no clock, no
randomness — two runs over the same bars are byte-identical.

---

Built for [make.fun](https://make.fun/r/mgwpv082) — referral:
https://make.fun/r/mgwpv082
