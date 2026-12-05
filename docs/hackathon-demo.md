# Fetch Hack

Agent teams can burn through a ticket budget while repeating the same failed
approach. Fetch Hack puts a budget reviewer and supervisor between the worker
team and the model API. A user chooses a simulated Jira ticket and sets a hard
limit in ASI:One. The budget reviewer checks itemized costs before work. The
supervisor can pause the run when it spots repeated attempts and take a cheaper
plan or a budget increase in the same conversation.

For the CI demo, the worker team investigates a failing webhook retry, applies
a candidate patch in a disposable fixture, and verifies the requested behavior.
Delivery Review catches a patch that makes the narrow CI test green by always
returning HTTP 200. Run History records token usage, role spending, test
evidence, interventions, and what was learned. Once five comparable runs have
measured costs, the budget reviewer cites prior run IDs and uses successful
completion costs for the recommendation.

Fetch Hack uses the Agent Chat Protocol and real ASI:One model usage. The chat
commands, fixture, ledger, and tests are available in the public repository.
[Fetch Hack on GitHub](https://github.com/yash-kalathiya/fetch-hack)

## Four-minute recording outline

| Time | Show in ASI:One |
| --- | --- |
| 0:00–0:35 | Open Fetch Hack from its Agentverse profile. Select OPS-42 and explain why a failing CI test needs a spending limit. |
| 0:35–1:15 | Set the cap to $0.01 and send `work`. Show the rejected budget and the requested increase. Approve the new total. |
| 1:15–2:00 | Show the initial 503 failure, the retry patch, and the passing acceptance tests. Read the final worker and supervision costs. |
| 2:00–3:00 | Set a $0.20 cap and send `work stall`. Show the pause after two attempts, then send `plan focused Use the fixture retry contract`. Confirm that the run ID remains the same. |
| 3:00–4:00 | Use measured runs from the same sender. Show `recommend` before and after the fifth comparable run, highlight the cited totals, then share the conversation. |

The official submission needs the Agentverse profile, a shareable ASI:One
conversation, and a recording of the workflow inside that conversation.
The local CLI demo verifies the workflow before recording. [SJSU Fetch-a-thon HackPack](https://www.fetch.ai/events/hackathons/sjsu-fetch-a-thon-2026-lwmhcc0qbwrsaef/hackpack)
