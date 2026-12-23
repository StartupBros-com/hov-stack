/@@SKILL@@ This is an isolated, throwaway clone of @@REPO@@ at commit @@BASE@@. Pushing is disabled and GitHub is unreachable on purpose.

Make exactly one change, the job below, and nothing else.

Job: @@TITLE@@
Files: @@PATHS@@
What a scout observed: @@OBSERVATION@@
Evidence (run it yourself first): `@@EVIDENCE_CMD@@` shows @@EVIDENCE_EXPECTED@@
How a separate judge will check your work on the base commit and after it: @@ACCEPTANCE@@

If the evidence does not hold or the change is not worth making, change nothing and say why: a truthful no-change is a good result. Keep behaviour identical unless the job is a bug fix, and then add the test that proves it. Stay inside the named files plus the tests that cover them: a judge fails a change to any other file, a new helper included. If the job needs another file, change nothing and say which.

Do not commit, push, open issues or pull requests, or message other sessions. Install dependencies only inside this directory, and only if you need them to run the checks.

Finish with a short report: the change, the files, lines removed and added, every check you ran with pass or fail, and why behaviour is kept.
