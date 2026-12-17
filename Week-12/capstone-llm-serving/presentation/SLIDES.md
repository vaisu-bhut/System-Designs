# Slides: the deck's outline

The deck is https://claude.ai/artifact/4WF5BdquM9yVSa6Vu9gai5, a claude.ai
Slides artifact that is private to its owner until shared.
`Design-Claude.pptx` in this folder is a copy for PowerPoint: one picture
per slide, with the speaker notes. For an editable PowerPoint file, use the
deck page's own export (Share › Export).

- Slides 1–14 are the 12-minute talk. Their speaker notes are the words in
  `SCRIPT.md`, which also splits them between the two presenters.
- Slides 15–36 are the appendix, which is our written report.
- Before the talk, replace the [bracketed] numbers with the morning's
  calibration (`TA_SUBMISSION.md`): slides 6, 14 and 18, and the presenters'
  names on slide 1.

## The talk

| # | Slide | Presenter | Its point |
|---|---|---|---|
| 1 | Design Claude | 1 | A chat service that never answers with a 5xx: 11,567 requests on AWS, 0 × 5xx |
| 2 | Same overload, two endings | 1 | The class gateway gave 12 × 504 at three times capacity; ours, 0 |
| 3 | What we built | 1 | A real chat app: Markdown, thinking, Stop, a live system panel |
| 4 | One CDK stack, two inference pools | 1 | The architecture; today CPU only, 15 Fargate tasks, 60 slots |
| 5 | Three planned endings | 1 | Every request ends in an answer, a fast 429, or a restart |
| 6 | One formula for capacity | 1 | Slots ÷ seconds per answer, measured on AWS |
| 7 | A refusal in milliseconds, never a timeout | 1 | Admission and nested timeouts |
| 8 | What the class's Artillery tests showed | 2 | Containment 55 of 55; collapse 54 + 28 × 429 in 0.05 s |
| 9 | The bug only the cloud could show us | 2 | llama-server's prompt cache filled 8 GB; fixed with `--cache-ram 0` |
| 10 | What breaks, and what users see | 2 | Each failure, and the test that proves it (kill tests: 77 of 77) |
| 11 | Five ways it could still break | 2 | Honest limits, and what production adds |
| 12 | Five security holes, found and closed | 2 | Including the secret in the reasoning: 4 of 4 → 0 of 4 |
| 13 | $3.13 an hour for 60 slots | 2 | About $0.0005 an answer; what production adds |
| 14 | The numbers for your Artillery runs | 2 | Containment and collapse specs for the TAs |

## The appendix

| # | Slide |
|---|---|
| 15 | Contents |
| | **A · The design in detail** |
| 16 | What we kept from the class stack, and what we changed |
| 17 | Every design value is a SPEC default |
| 18 | Capacity: the estimates, then what AWS measured |
| 19 | Eight mechanisms behind every decision |
| 20 | Every request outcome, in detail |
| | **B · The evidence** (laptop) |
| 21 | Before and after, with only the gateway changed |
| 22 | The final code at calibrated rates |
| 23 | The laptop at three times capacity |
| 24 | Four bugs the tests caught |
| 25 | 112 tests, run without AWS |
| | **C · Breaking it** |
| 26 | The class's break scenarios, on this stack |
| 27 | A dead GPU, no 5xx |
| | **D · The AWS gauntlet, 16 December** |
| 28 | 13 stages from every week's tests, 0 × 5xx |
| 29 | How we found the memory bug |
| 30 | Late 429s: found, fixed, and the trade-off left |
| 31 | The secret leaked through the reasoning |
| 32 | Killing tasks under load on AWS |
| 33 | Deploying it for real: four surprises |
| | **E · Operating it** |
| 34 | Security, layer by layer |
| 35 | What to watch, and what to run |
| 36 | What we would fix next |

The raw evidence for section D is in
`load-test/results/gauntlet-aws-fix/summary.md` (after the fixes, 4 tasks)
and `load-test/results/gauntlet-aws/summary.md` (the first run, 8 tasks).
