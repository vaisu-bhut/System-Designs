# INFO7375 Week 11 Assignment - Distributed Consensus (SAGA Pattern)

## Before you start

Part 1 and Part 4 are graded. Part 2 and Part 3 exist to produce the
observations Part 4 asks you to defend. Do not look at the reference
specification until after you finish Part 3.

## The scenario

Week 6 shipped with a known, observed incident: a 60-second injected
delay between the DynamoDB inventory decrement and the Aurora order
insert exposed a window where stock had been reserved but no order
existed anywhere to account for it. There was no code to undo the
reservation if the process died or the insert failed - just a comment,
`# NOTE: CONSISTENCY GAP HERE`, marking the spot. Your job this week
is to design and build the fix: a coordinated sequence of steps across
InventoryService, PaymentService, and ShippingService where any
failure partway through gets fully undone, not just abandoned.

## Part 1 - Write your design constraint specification

1. **Orchestration vs. choreography.** Which are you building, and
   why? What do you gain and lose by NOT choosing the other one? Be
   specific about what "lose" means operationally, not just in the
   abstract.

2. **Step ordering.** What order do you call InventoryService,
   PaymentService, and ShippingService in, and why that order and not
   another? (Hint: think about which step is most likely to fail, and
   what that implies about how many things need to be undone when it
   does.)

3. **Idempotency key design.** What determines your idempotency keys?
   What breaks if two different steps of the same order accidentally
   generate the same key? What breaks if the same step of two
   different orders does?

4. **Compensation completeness.** For each forward step, what is its
   compensating action, and what does "compensated" actually mean if
   the compensating action itself fails? Does your design have an
   answer for that, or does it stop at "call the compensating
   endpoint and hope"?

5. **Crash recovery.** If your orchestrator process dies mid-saga, how
   does the saga get finished (or rolled back)? What has to be
   durable, and written BEFORE which step, for recovery to be
   possible at all?

6. **Two-phase commit, considered and rejected.** Distributed
   transactions (2PC) are the other textbook answer to "keep multiple
   services consistent." Why doesn't this system use it? What would
   it cost that a SAGA doesn't, and what does a SAGA give up in
   exchange?

## Part 2 - Build

90 minutes. Paste your Part 1 spec to your AI tool of choice and get
working service code and CDK infrastructure. Ask for help on
infrastructure plumbing rather than debugging it alone - the same rule
as every prior week.

## Part 3 - Break

Run all four scenarios against your own deployed system.
`scripts/break_scenarios.py` and `scripts/seed.py` are provided.
Reset state between scenarios.

- **Scenario A - Partial failure mid-SAGA.** Force the last forward
  step to fail after the earlier steps have already succeeded. Confirm
  both compensations ran and actually restored state (check the
  downstream services directly, not just the saga's own report of
  itself).
- **Scenario B - Duplicate event processing.** Submit the same
  `order_id` from many concurrent requests (both load test files
  include a fixed-`order_id` scenario for exactly this). Confirm
  exactly one saga actually runs.
- **Scenario C - Compensation failure.** Force BOTH the triggering
  step and one of its compensations to fail. What state does the
  order end up in, and what would a human need to do next?
- **Scenario D - Orchestrator crash mid-SAGA.** Force the orchestrator
  process to crash between two specific steps. Confirm the saga
  reaches a terminal state after the process is replaced, without
  double-charging or double-reserving anything.

For each scenario, record what you expected from your Part 1 spec,
what you actually observed, and the specific evidence (saga state
JSON, downstream service state, log lines) that shows it.

## Part 4 - Defend

10-15 minutes, referencing your own numbers.

1. Walk me through Scenario A using your own saga state output. Which
   step failed, and in what order did the compensations run?
2. In Scenario D, what happens if the orchestrator crashes between two
   steps and the recovery process doesn't have the real result of the
   step that already completed - say, no `charge_id` for a payment
   that already went through? What would that break, and how does
   your implementation avoid it?
3. Compare your idempotency key design to the reference. Where they
   differ, what's the practical consequence?
4. You chose orchestration over choreography (or vice versa) in Part
   1. Having now run Scenario D, would you make the same choice again?
   Why or why not?
5. In Scenario C, your order ends up needing "manual reconciliation."
   Walk me through what that would actually look like operationally -
   who finds out, how, and what do they do?
6. What would you change about your spec now that you've run all four
   scenarios, and why didn't Part 1 predict it?
