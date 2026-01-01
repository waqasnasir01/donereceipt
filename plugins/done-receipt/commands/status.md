---
description: Show DoneReceipt's verification state for this turn and explain the last stop decision.
disable-model-invocation: true
allowed-tools: Bash(donereceipt status), Bash(donereceipt explain)
---
Run `donereceipt status` and then `donereceipt explain` with the Bash tool, one command per call, and show both outputs to the user verbatim. Do not add commentary beyond one sentence saying which verify commands, if any, still need to run.
