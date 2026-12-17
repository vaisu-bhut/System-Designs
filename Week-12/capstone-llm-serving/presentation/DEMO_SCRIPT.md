# Presentation day: the run sheet

The talk is 12 minutes of slides plus 3 minutes of questions, with no live
demo. What to say is in `SCRIPT.md`, what to send the TAs is in
`TA_SUBMISSION.md`, and longer answers to questions are in `DEFEND.md`.
The claim the talk proves: **overload ends in a fast 429 and a dead server
ends in another one answering. Neither ends in a 5xx.**

## The morning (start at least 90 minutes before 12:00)

| Step | What | Takes |
|---|---|---|
| 1 | Start Docker Desktop, then deploy with 15 inference tasks (`TA_SUBMISSION.md`, steps 1-2) | about 10 min |
| 2 | Measure and calibrate on that deploy (steps 3-4); check the `Target:` line | about 5 min |
| 3 | Re-run the class tests on it (step 5): 0 × 5xx expected | about 12 min |
| 4 | Fill in the TA message and send it (step 6) | 5 min |
| 5 | Replace the [bracketed] numbers on slides 6, 14 and 18 and in `SCRIPT.md`; put both names on slide 1 and in slide 7's notes | 10 min |
| 6 | Rehearse once with a timer: the hand-off at about 5:45, the end by 11:30 | 12 min |

If the deploy fails or runs late, present anyway: the slides carry the AWS
results of 16 December. Tell the TAs the URL will follow.

## Ten minutes before

- Open the deck full screen. To see the notes while presenting, use
  `Design-Claude.pptx` in PowerPoint's Presenter View.
- Keep `SCRIPT.md` and the appendix slide list (`SLIDES.md`) at hand for
  questions.
- Optional: the CloudWatch dashboard `info7375-llm-serving` in a browser tab,
  to show if a question is about the TAs' run.

## During the TAs' tests

- The alarms that matter are ALB 5xx and gateway 5xx (slide 35). A first-token
  alarm during the collapse test is expected: the queue is full by design.
- If a TA reports a 5xx, note the time and check the gateway's logs after the
  talk. Don't guess on stage.

## Right after class

Tear the stack down the same day: it costs about $3.13 an hour.

```powershell
cd cdk; cdk destroy --app '..\.venv\Scripts\python.exe app.py' -c use_gpu=false -c model_bucket=info7375-models-vasu -c inference_count=15 --force; cd ..
```

Then check that `LlmServingStack` is gone in the CloudFormation console. The
Container Insights log group stays behind and costs almost nothing.
