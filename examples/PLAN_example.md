# Plan: fix the shop cart total

Done when: `cart.total` multiplies each price by its quantity and `python3 tests/check_cart.py` passes.
Ship: no PR; `scripts/demo.sh` runs this plan on a throwaway shop repository with a scripted executor.

## Open questions
- none

## Phase 1 - Expect
Executor: tester
Risk: low
Files: tests/check_cart.py
Baseline: skip
Purpose: a test that fails while `cart.total` ignores `qty`: `[{"price": 3, "qty": 2}, {"price": 5, "qty": 1}]` totals `11`.
Acceptance:
- `python3 tests/check_cart.py` (fails until Phase 2)

## Phase 2 - Count quantities in the cart total
Executor: free-deepseek-flash
Risk: low
Files: cart.py
Purpose: `total` counts each item's price times its qty; an empty list still totals `0`.
Acceptance:
- `python3 tests/check_cart.py`
Out of scope: any file other than `cart.py`; do not edit the test.
