# Breadth-Seat Dip: Washout Seats, Bounce Pyramid

[![make.fun](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-4f6b32c7.svg)](https://make.fun/bounty/u-bryanphan-solana-1h-bar-paper-4f6b32c7)
[![rank](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-4f6b32c7/shincanx/solbar27-breadthseat-e2s-l9rxeh/rank.svg)](https://make.fun/bounty/u-bryanphan-solana-1h-bar-paper-4f6b32c7)
[![reward](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-4f6b32c7/shincanx/solbar27-breadthseat-e2s-l9rxeh/reward.svg)](https://make.fun/bounty/u-bryanphan-solana-1h-bar-paper-4f6b32c7)

A reactive breadth-seat dip bot for the make.fun Solana 1H Bar Paper
Sprint, built for [this bounty](https://make.fun/bounty/u-bryanphan-solana-1h-bar-paper-4f6b32c7)
on make.fun.

## Strategy

Seats open only after breadth washes out: many assets at once down at
least 3% over eight hours or at least 5% over twenty-four hours. That
breadth arms the bot for ten bars; seats then open on stabilisation
(the average two-hour return turns positive while the eight-hour
average heals) or, while the slow twenty-four-hour washout regime
persists, on a fresh local dip in a still-washed name. Seat size is
tiered by peak breadth — 18% of equity for three washed assets, 22%
for four, 24.5% for five or more — with at most four seats, chosen as
the weakest washed names among the above-median-volatility half of the
universe.

A seat that bounces at least 1.5% while breadth improves may pyramid
once (+5% of equity, capped at 24.5%). Exits are staged: sell a fifth
at +2.7%, everything at +5%, a 2.5% trailing giveback after +2.7%, a
-5.5% stop, and a twenty-bar recycle for seats without progress. A
small pace seat late in a quiet window keeps the trade count honest.

## Implementation

`main.py` is standard-library-only Python implementing the
`agent-fun/bars-replay/v1` newline-delimited JSON protocol from
scratch: hello/batch/done on stdin, one reply per batch on stdout.
No network, no randomness, no external data — the same bars always
produce the same orders.

## License

MIT — see [LICENSE](LICENSE).
