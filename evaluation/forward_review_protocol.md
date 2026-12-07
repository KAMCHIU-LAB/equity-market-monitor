# Frozen review of the six-stock live score

Protocol dated 2026-12-08, before the first entry and any settled outcome. This is one fixed review of the complete live direction-v2 reports for AAPL, CVX, JNJ, MSFT, PG and XOM. It measures twenty-session price direction. The score, cohort, cutoffs and coverage thresholds below are fixed for this review.

## Window and evidence

- Allocate six slots to each of 120 consecutive regular US opens from 2026-12-08 through 2027-06-01 inclusive. Use the first eligible captured report for each symbol and executable open. The 20th closing session for the final open is 2027-06-29.
- Allow five more US sessions to reconcile missing prices. Use a single performance review at 2027-07-07 regular close plus 30 minutes, US Eastern time. The outcome publication cutoff is this same instant. Earlier runs report operational coverage and failures only. Later reruns return the first archived terminal decision, including an insufficient-evidence decision.
- Bind each observation to its recorded raw single-symbol provider report, its fixed-cohort run summary, preserved vote/quality fields, report hash, observation and capture times, expected completed bar, and first executable open. Require Git HEAD b12fcae6e4c1d567b1045745ca7563520bc374b4 and source hash 786265a2e4246d963077be041355945a7d59013352534827a653799e0b84f4b4, including reconstruction of the digest of the run's file hashes.
- Use the score and evidence as originally observed. Eligibility includes neutral calls and quality warnings. Re-runs cannot replace the first report. Rows outside the fixed cohort, version and dates are excluded. Show absent and unverified slots. Accept only a verified local price snapshot, its raw provider artifact and a settlement that reproduces all 20 session dates, the price-window hash, entry open and exit close. Prices use one regular-session US-dollar price basis, excluding dividends. Validate retrieval and settlement times against maturity and the cutoff.
- These checks use local records and the host clock. An independent timestamp or external custody would be needed to establish independent proof of archival time. The evidence supports this six-stock cohort with this live input set and these capture times.

## Decision at the single review

Include all 720 planned slots. Require 648 fully verified 20-session outcomes (90% overall) and at least 96 of 120 for each stock (80% per stock). Require at least 250 nonzero directional outcomes over at least 60 separate executable dates with both up and down calls. If any minimum fails, report insufficient evidence.

Apply the frozen up threshold of 60 inclusive and down threshold of 40 exclusive. Compare the score's accuracy with always-up on exactly the same nonzero called outcomes. Group all six stocks by executable date, retaining all 120 date positions even on days without verified calls. Construct 2,000 circular moving-block bootstrap samples of 20 trading dates, with seed 8311. Report a paired 95% percentile interval for the hit-rate difference. Overlap limits the effective number of independent blocks.

For a passing direction result, require a strictly positive lower interval bound and a higher realized positive-return share for bullish than bearish calls (flat returns count as nonpositive for this band comparison). Also require a strictly positive worst-case hit advantage if every unresolved slot contributed one model miss and one baseline hit. This conservative missingness check includes all 720 minus fully verified slots. A sufficiently covered study that misses any performance condition returns criteria_not_met. An eligible positive result returns criteria_met_for_fixed_cohort. Both leave the product's forecast status at unvalidated. No automatic promotion or interim threshold selection occurs.

## Operation

Run `python -m evaluation.review_forward --directory DIR` from the repository. A future slot may have a verified capture before its scheduled open. The progress output lists opened slots and capture totals separately. It enumerates missed and invalid slots by entry date, distinguishes prices awaiting maturity from unavailable evidence, and includes no direction or hit statistics before the final review. A terminal run atomically saves its evidence summary and decision in `DIR/reviews/direction-v2-120-openings.json`. Use a separate directory for synthetic tests or independent cohorts.
