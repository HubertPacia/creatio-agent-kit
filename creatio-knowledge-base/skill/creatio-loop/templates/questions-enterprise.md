# 012 Questions (enterprise task)

The kinds of question the author covers for an enterprise task, each numbered with the assumption made if unanswered. An answer
the human did not give is written `Assumed: ...` and filed in `DECISIONS/` as assumed.

## Q1. Volume

How many records, at what peak rate, in what batch size? (feeds `NFR.md` `performance.*`)

## Q2. Classification

Which fields are sensitive and who may see them? (feeds `NFR.md` `security.*`)

## Q3. Package boundary

Which package owns each new schema, and which packages may depend on it?

## Q4. Integration mode

Does an outside system call in or is it called: timeout, idempotency, ordering, failure mode? (feeds `NFR.md` `integration.*`)

## Q5. Rights per actor

For each actor of `ACTORS.md`: what may it read, create, change, delete? (feeds the rights rows)
