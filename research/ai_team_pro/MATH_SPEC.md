# Blind exercise · football probabilities

This is a self-contained problem for an independent implementer. Give the
implementer only this file. Freeze the implementation, output and hash
before revealing any benchmark output or comparison code. Do not consult the
other implementations or use external match data.

## Inputs and distribution

Let H and A count home and away goals. Start with independent Poisson
counts of means h = 1.6 and a = 1.1. For score (i,j) multiply the joint
probability by the following Dixon–Coles factor with r = −0.05.

| Score | Factor |
|---|---|
| (0,0) | 1 − h a r |
| (0,1) | 1 + h r |
| (1,0) | 1 + a r |
| (1,1) | 1 − r |
| All other scores | 1 |

Use the full probability space. Check non-negativity, normalization,
and the two marginal distributions. If truncating a series, document a
bound on the omitted probability below 1e-15. Do not redistribute omitted mass.

The four auxiliary counts are standalone Poisson variables. The first
half mean is 1.15, the second half mean 1.55, corners 9.5 and cards 3.2.
Do not condition these counts on the adjusted full-time distribution.

## Output

Return one JSON object with the 20 numeric fields below. Report
probabilities as fractions. Use at least 15 significant digits and give
the method and numerical error bounds separately. No rounding before
settlement. Use the adjusted distribution for all full-time prices and
probabilities except poisson_00. D denotes H − A and T denotes H + A.

| Key | Definition |
|---|---|
| poisson_00 | Unadjusted probability of (0,0) |
| dc_00 | Adjusted probability of (0,0) |
| home | D > 0 |
| draw | D = 0 |
| away | D < 0 |
| btts | H ≥ 1 and A ≥ 1 |
| home_minus1_win | D ≥ 2 |
| home_minus1_push | D = 1 |
| home_minus1_loss | D ≤ 0 |
| away_plus05 | Away +0.5 wins |
| over25 | T ≥ 3 |
| under25 | T ≤ 2 |
| over2_push | T = 2 |
| first_over05 | First half count ≥ 1 |
| second_over05 | Second half count ≥ 1 |
| corners_over95 | Corners ≥ 10 |
| cards_over35 | Cards ≥ 4 |
| dnb_push | Home draw-no-bet refunds the stake |
| dnb_fair | Decimal price yielding zero expected net profit on home draw-no-bet |
| dnb_ev | Expected net profit for one unit on home draw-no-bet at decimal odds 1.80 |

A winning unit stake returns the quoted decimal price including principal.
A draw returns principal for draw-no-bet and a loss returns nothing.
Check settlement identities independently. Submit a derivation, runnable
source, and an explanation of at least one counterexample to incorrect
refund handling. The comparison target for the implementation is absolute
error at most 1e-14 per field. The separate model-answer test uses 5e-7.
