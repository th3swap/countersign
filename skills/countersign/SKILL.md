---
name: countersign
description: Update AWS Partner Central co-sell opportunities from call notes, emails or meeting notes, with every value checked before a person approves it. Use when someone wants to update, progress or clean up an ACE or Partner Central opportunity.
---

# Updating Partner Central through Countersign

1. **Get the notes word for word.** Paste what the person gave you into `notes`. Do not summarise, translate or tidy them, because each value is matched to the exact words. If there are no notes, ask for them.
2. **Call `propose_update`** with the request, the notes and the opportunity ID. If you do not know the ID, ask. Do not guess one.
3. **Report what came back**, in this order:
   - what is waiting, with the current and proposed value of each field
   - each open question, word for word
   - how many drafts the gate sent back
4. **Send the person to the review page to approve or reject.** You cannot approve, and should not offer to. Never say an opportunity is updated until `explain_proposal` shows the state `approved`. If the state is `unclear`, say that the outcome is not known, give the text in `outcome`, and ask the person to use Check again on the review page. Do not propose the same change again while it is open.
5. If a question asks for something the notes do not say, ask the person, add their answer to the notes and call `propose_update` again.

For "clean up my pipeline", call `pipeline_questions` and ask the owner those questions first. Their answers are the notes for step 1.

Do not call the Partner Central agent directly for writes while Countersign is available. A direct write skips the checks and leaves no record.
