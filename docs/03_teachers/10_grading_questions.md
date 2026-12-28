# Grading FAQ

Under the proposed grading rules, Manytask keeps each submission's original
result and submission time. The score table shows the score that counts toward
the student's course grade.

## How does Manytask distinguish between points and fractions?

The proposed API requires the checker to specify `score_type` for every
successful submission. These examples use a task worth 100 points.

- `points` — A score of `1` earns **1 point**.
- `fraction` — A score of `1` earns **100 points**. A score of `0.75` earns
  **75 points**. Fractions up to `2.0` allow for bonus credit.
- `maximum` — The student earns **100 points**. The checker omits the numeric score.

The current API infers the type from how the number is written. It treats
`1` as one point and `1.0` as the full task score. With an explicit type,
dropping the decimal point no longer changes the score.

## Does Manytask recalculate existing scores when I change a task's maximum?

Yes. Manytask **automatically recalculates percentage-based scores** for past
submissions using the new maximum. Students do not need to resubmit. Scores
reported in points and manual overrides stay unchanged.

Suppose a student earned 50 out of 100 and you raise the maximum to 200 points.

- If the checker reported **50%**, the student now sees **100 out of 200**.
- If the checker reported **50 points**, the student now sees **50 out of 200**.

The outcome is the same whether the checker reports the result before or after
you change the maximum.

## Can a new submission replace a score I set manually?

No. A manual score overrides the automatic score for that student and task.

Suppose you set a score of **80 out of 100** because of a code quality issue.
The student submits a revision that earns **100** on the automated tests.
Manytask records the new result, but the score table still shows **80**.
You can review the revision to check whether the student fixed the issue.

## How long does a manual override last?

The override stays in effect until a course administrator changes or removes it.
Delayed test results, new submissions, and further reviews do not clear it.

When you remove the override, Manytask recalculates the score from the student's
submissions using the course's grading rules. In the example above, the student
now sees **100** without having to submit again.

## Who applies deadline penalties — the checker or Manytask?

**Manytask applies the penalty once.** The checker sends the result before
penalties. Manytask uses the original submission time and the course schedule
to calculate the late penalty.

For example, if a student earns 100 points and the deadline multiplier is
`0.7`, the checker reports 100 and Manytask awards **70 points**. If the
checker already deducted the penalty, applying it again would leave the
student with only 49 points.

## Does extending a deadline remove late penalties?

Yes, once you confirm the recalculation. Manytask uses the original submission
times to show you which scores would change. You can review both increases and
decreases before applying them. Manual overrides stay in place.

For example, a student earned **70 out of 100** after a late penalty. If the
extension makes the submission on time, the student receives **100 out of 100**
once you approve the change.

## Can I correct a task score after the course ends?

Yes. Once a course is marked **Finished**, automatic updates stop. A course
administrator can correct a task score without changing the published final
grade. Any change to the final grade requires separate approval from a course
administrator.

For example, if a faulty test cost a student 10 points, you can restore those
points and leave the final grade unchanged.

## How are penalties for additional submission attempts calculated?

Under the proposed rule, `max_submissions` sets the number of penalty-free
attempts per student and task. Manytask multiplies `submission_penalty` by
the number of attempts over that limit and deducts the result from the
current attempt's score. Earlier scores stay unchanged.

For example, suppose the first three attempts are free and each extra attempt
costs 5 points. A solution worth 80 points earns **75 points on attempt 4**
and **70 points on attempt 5**.

## Does checking the same commit again count as another attempt?

No. Each of the following cases counts as one attempt in total. Manytask keeps
the original submission time and applies no extra attempt penalty.

- **Duplicate report.** If the checker sends the same result twice, Manytask
  counts it once. A duplicate cannot undo a later manual score change.
- **Interrupted run.** If a server failure interrupts the tests, the result of
  the retry counts. An on-time submission stays on time even if the retry
  finishes after the deadline.
- **Regrading.** If you fix a faulty test and the score rises from **70 to 90**,
  Manytask uses **90** for that submission. The original result remains in the
  submission history. Any manual override still applies.
