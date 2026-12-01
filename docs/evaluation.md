# Evaluation report (offline, synthetic data)

Generated 2026-12-01T17:45:01 by `python -m scripts.evaluate`. Raw numbers: `evaluation.json`.
All checks run the real application in-process. **No live Claude calls and no real handwriting
were involved** — see "Not yet evaluated" below.

## 1. Prompt size stays flat (Step 12)

| History | Feedback context | Strategy context | Budget |
|---|---|---|---|
| 5 assessments | 1532 tokens | 1218 tokens | 3500 |
| 50 assessments | 1469 tokens | 1162 tokens | 3500 |

Largest relative difference: 4.6% (target ≤ 15%).

## 2. Noisy rough-work readings and the memory gate (Steps 7, 9)

A simulated reader mislabels 30% of wrong answers (conceptual ↔ computational),
usually with lower confidence, across 19 wrong answers in two mocks.

| | Error labels written to memory | False labels among them | Pollution |
|---|---|---|---|
| Confidence gate 0.6 (default) | 12 | 0 | 0.0% |
| No gate | 14 | 2 | 14.3% |

The gate trades coverage for accuracy: fewer labels reach the profile, and fewer of them are wrong.
How well this transfers depends on whether Claude's confidence is actually lower when it is wrong;
that has to be measured on real reviewed examples.

## 3. Strategy plans respect constraints (Step 14)

30 plans for synthetic students with 1–3 tests each:
- time boxes not summing to the exam duration: 0
- time caps outside sane ranges: 0
- warnings inconsistent with the student's behaviour traits: 0
- distinct first subjects chosen: Chemistry, Mathematics, Physics; distinct cap sets: 1
  (caps only widen for students slower than the benchmark — capped between 1.2x and 1.8x of it — and every
  synthetic student here was faster, so they share the floor; the sample students S101/S102 do get different caps)
- confidence labels: {'low': 10, 'medium': 20}

## 4. Feedback is grounded (Step 13)

- 6 reports, 10 findings; 10 cite question or pattern ids
  (or are positive notes); 0 references to questions outside the test.
- Adversarial model outputs (invented question id, invented number, uncited claim):
  18 of 18 rejected by the validator.

## Not yet evaluated (needs real data and an API key)

- **Extraction quality on real handwriting** (roadmap: 30–50 manually reviewed question/rough-work
  examples). Put reviewed examples in `evaluation/reviewed_set.json` using the format in
  `evaluation/reviewed_set.example.json`, set `ANTHROPIC_API_KEY`, and run
  `python -m scripts.eval_vision`. It reports approach agreement, error-type accuracy and a
  confusion matrix, first-wrong-step agreement, and whether confidence separates right from wrong.
- **Live feedback quality** (factual accuracy, specificity, actionability) needs human review of
  Claude-written reports; the validator only guarantees grounding, not usefulness.
