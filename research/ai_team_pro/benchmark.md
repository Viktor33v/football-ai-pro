# AI TEAM PRO — benchmark v0.1

Research only. No deployment. No private data or secrets in prompts. No generated code execution. No paid fallback.

Candidates: `nvidia/nemotron-3-ultra-550b-a55b:free`, `recursive/flint-v1.1:free`, `google/gemma-4-31b-it:free`.

Before any request verify current catalog pricing is zero and exact model ID. Stop on HTTP 429; no automatic retry. Use existing OPENROUTER_API_KEY only in the isolated runner.

## Common synthetic task
Home win probability 0.45, draw 0.25, away win 0.30. Home DNB offered odds 1.80. Compute fair DNB odds, expected net return per unit, and identify why a draw is not a loss. Return JSON with fair_odds, ev, explanation. Do not use external data.

Expected: fair odds 0.75/0.45 = 1.6666667; EV = 0.45*0.80 - 0.30 = 0.06. Score numerical accuracy and correct refund explanation independently. Record model ID, status, latency and cost. Do not infer football forecasting skill from this single test.

Next: one request per candidate, sequentially, with a verified zero-cost route. No scheduled calls until quota persistence is implemented.
