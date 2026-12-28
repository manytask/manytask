# Grading FAQ

Under the proposed grading rules, Manytask keeps each submission's original
result and submission time. The score table shows the score that counts toward
the student's course grade.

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
