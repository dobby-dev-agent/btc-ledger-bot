# Strategy

The score is final BTC multiplied by (1 − worst drawdown) of an equity curve
marked at every step's close. That formula punishes two things at once:
ending with less BTC, and sagging along the way. In most 72-hour windows at
least one of ETH, SOL and RAY (quoted in BTC) trends hard enough to matter,
and in the rest every asset chops or fades, so a bot that is always invested
donates both fees and drawdown. This bot is therefore built around one
commitment, made early and held with discipline, and around never letting
the equity curve sag.

## The commitment

For the first 24 steps (6 hours) the bot only watches. It then ranks the
three assets by momentum over that warm-up span and commits 100% of total
holdings to the leader, provided the leader's momentum clears +0.8%. If the
leadership picture forms later, the ranking switches to trailing 48-step
(12-hour) momentum. Going in at full size is deliberate: the score rewards
capturing the window's one real trend, and partial size gives up exactly
the upside that separates the top of the leaderboard, while the exits below
— not the entry size — are what control the drawdown.

## Holding and exits

A position is ridden through ordinary pullbacks. It is sold only when:

- the close falls 5% below the highest close since entry (trailing stop);
- in the second half of the window, another asset's 48-step momentum leads
  the held asset's by more than 5 points — a decisive leadership change,
  taken at most once; or
- the equity curve has fallen 7% below its peak, in which case everything
  is sold and the bot stays in BTC for the rest of the window.

There is no profit target and no late-window exit: whatever is still held
at the end is liquidated by the harness at the last close anyway, so a
trend that is still intact at step 288 is worth more held than sold early.

## The eligibility trade

A prize-eligible entry needs at least one filled trade of its own. If the
commitment never triggers and nothing has filled by step 208, the bot
makes one small round trip — buy 20% of holdings in whichever asset has
been flattest over the last 16 steps, sell it all 4 steps later (or sooner
if it slips 2%) — so the entry always carries a filled trade at a cost of
roughly a tenth of a percent of equity.

## Bookkeeping

The harness gives no account feedback, so the bot keeps its own ledger
view: it sees every candle and its own decisions, and replicates each fill
at the next candle's open with the same integer arithmetic the harness
uses (spend = floor(E · pct / 100) of total holdings E at decision time,
sell amounts from E and the latest close, 0.3% fee floored at each fill).
Because a 100% sell is floored from equity, it can leave a few 10⁻¹² units
of dust behind; positions worth under 0.1% of equity are treated as flat so
dust never blocks a later decision. An order whose asset has no candle at
the next step was rejected by the replay, and the bot drops it the same
way when that asset's next candle is not exactly one step later.

## What it deliberately does not do

- No averaging down, no re-entry loops: after a commitment ends, only the
  eligibility trade or the drawdown brake's silence follows (one rotation
  is the single exception). Fee churn is how the naive momentum baseline
  on this same window turned 1.0 BTC into 0.79 BTC; this bot made exactly
  one trade on the practice window.
- No use of high/low: they are widened ratio extremes, information only,
  and every fill and mark in the replay happens at opens and closes.
- No randomness, no clock, no state outside the candle stream: two runs
  over the same candles give the same decisions, line for line.

## Practice window result

On the frozen practice window (2026-12-01 → 12-04) the bot bought ETH once,
early, and held it to the end: final 1.0823 BTC, worst drawdown 1.81%,
score 1.0627.
