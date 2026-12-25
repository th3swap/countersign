# Countersign

**Check every change the AWS Partner Central agent proposes, before you approve it.**

AWS's Partner Central agent can update co-sell opportunities from your call notes. It asks for approval before each write. That approval is only worth something if the person clicking it can see whether the values are right, and after the tenth request of the day few people look closely.

Countersign sits between the agent and that click. It checks each proposed value against AWS's own rules, your company's limits and the notes you gave. Wrong drafts go back to the agent with exact corrections. You see what is left, with the sentence that backs each value next to it.

![The review page: each proposed change with its evidence, open questions to tick, and a signature line](docs/review-page.png)

## Try it in two minutes, without an AWS account

```bash
git clone https://github.com/th3swap/countersign && cd countersign
python3 -m venv .venv && source .venv/bin/activate
pip install -e .
countersign demo
```

You need Python 3.11 or newer. On Windows, use `py -m venv .venv` and then `.venv\Scripts\activate` for the second line.

The demo uses invented companies and a stand-in for Partner Central. Its agent makes scripted mistakes, so you can watch the gate catch them:

| Customer | What the agent first proposed | What Countersign did |
| --- | --- | --- |
| Fennick Retail Group | $480,000 a month, from notes that say "$480k a year" | Sent back: use 40,000 |
| | Close date 15 January, which is the contract signature | Sent back: go-live is 31 March |
| | Stage Committed, though nothing is signed | Sent back: the notes support Business Validation |
| Harbor & Pike Logistics | A new project title after AWS approved the deal | Sent back: AWS has locked that field |
| Sundara Textiles | "cutting downtime by 35%", which nobody said | Asked you to check it |
| Blue Alder Clinics | A new date while AWS is reviewing | Stopped: every update is refused until the review ends |
| Quillfeather Media | Launched, and the notes say it went live | Ready to sign |

## How it works

![Architecture](docs/architecture.svg)

1. You, or an assistant such as Claude or Kiro, send a request with the notes behind it.
2. Countersign passes it to the Partner Central agent through the [Partner Central MCP server](https://docs.aws.amazon.com/partner-central/latest/developer-guide/partner-central-mcp-server.html).
3. When the agent answers `requires_approval`, Countersign reads the current record through the Selling API and checks every proposed value.
4. A wrong draft is rejected with a numbered list of corrections, at most twice. AWS's `tool_approval_response` carries the message, so the agent can fix its own draft.
5. What remains waits on the review page. Each open question needs a tick, and approval needs a name.
6. On approval, Countersign reads the record again. If someone changed it in the meantime, you are asked to look again. After the write it reads the record back and reports anything that did not land. If AWS's answer gets lost on the way, it does not send the approval again. It reads the record and says what it found: approved, or outcome not known, with a button to check again. It also stores a fingerprint of AWS's own session history, which AWS deletes after 48 hours.

![Process](docs/process.svg)

**The assistant that drafts a change can never approve it.** The tool server offers `propose_update`, `review_queue`, `explain_proposal` and `pipeline_questions`. There is no approve tool, and the key to the review page is never shown to the model.

## What it checks

- **AWS's rules.** Which fields are locked in each review status, allowed values, text lengths, past dates. The rules are in [`aws-co-sell.yaml`](countersign/rulepacks/aws-co-sell.yaml) with the AWS page each one comes from. A test compares the lists with the installed AWS SDK, so it fails when AWS changes them.
- **Your policy.** How far spend may move, how often a date may slip, skipped stages, and who should look. Copy [`policy.yaml`](countersign/rulepacks/policy.yaml) and change the numbers.
- **Your notes.** Yearly or total amounts in a monthly field, a signature or meeting date used as go-live, a stage the notes do not support, numbers and names nobody mentioned, contact details in text that AWS staff can read.

No language model does the checking. The same notes and the same proposal always give the same answer.

## Connect it to Partner Central

You need an AWS account linked to Partner Central. [docs/aws-setup.md](docs/aws-setup.md) has the permissions. Everything uses the **Sandbox** catalog until you pass `--catalog AWS`.

```bash
countersign doctor                                   # checks credentials, agent and Selling API
countersign ask "Update this from my call" --notes call.txt --opportunity O1234567
countersign serve                                    # opens the review page
countersign sweep                                    # questions about late or thin deals
countersign check 7                                  # reads the record again after a lost answer
countersign audit verify                             # looks for edited, deleted or cut-off lines
```

For Claude Code: `claude mcp add countersign -- countersign mcp`. The [skill](skills/countersign/SKILL.md) tells the assistant how to use it.

## How well it works

All of this is synthetic. It shows that the rules do what they say, and where they stop.

| Test | Wrong proposals | Right proposals |
| --- | --- | --- |
| [Planted mistakes](bench/run.py): 16 kinds, 480 wrong and 480 right | 390 sent back, 90 turned into questions, 0 missed | 480 ready to sign |
| [Messy notes](bench/hard.yaml), used while improving the rules: 24 pairs | 15 sent back, 9 questions, 0 missed | 23 ready, 1 needless question |
| [Fresh messy notes](bench/fresh.yaml), first run on unseen text: 16 pairs | 2 sent back, 11 questions, **3 missed** | 6 ready, 9 needless questions, **1 wrongly sent back** |

The last row is the fairest guide to real notes: about one wrong value in five got through without a question, and more than half of the right ones raised a question they did not need. The one that was wrongly sent back came from reading "USD 9 500" as 9, and that is fixed. The first run of the planted test also sent back 54 right proposals, because dates written as 2027-01-08 looked like phone numbers. That is fixed too.

Known gaps: "The Dublin office is live" reads as a finished launch, a budget approved for something else counts as approval, and "meant to launch in November" is not recognised as an old date. Notes in languages other than English and German mostly lead to questions.

## Limits

- Tested against a stand-in and against AWS's published request model, **not yet against a live Partner Central account**.
- AWS publishes two forms of the agent's replies, one in its [Tools Reference](https://docs.aws.amazon.com/partner-central/latest/developer-guide/mcp-tools-reference.html) and one in its [sample client](https://github.com/aws-samples/partner-crm-integration-samples). Countersign reads both, in tests only. Which one the live agent sends is not confirmed.
- The agent's parameter names are documented by example only. A name Countersign does not know is shown to you as unchecked and is never dropped.
- The gate checks proposals against your notes. If the notes are wrong, the proposal will be too.
- `audit verify` finds a line that was edited, deleted or cut from the end, by comparing `audit.jsonl` with a note in `queue.db`. Someone who may write to both files can redo both, and then it finds nothing. It prints the last fingerprint, so you can keep a copy somewhere else and compare.
- After a lost answer, Countersign knows only what the record shows. A change that is not there yet may still arrive, so the outcome stays open until AWS closes the session after 48 hours. A new opportunity has no record to read back, so you have to look in Partner Central yourself.
- The review page runs on your computer only. There is no shared queue for a team yet.

## Development

```bash
pip install -e ".[dev]"
pytest                        # 113 tests, including the real tool server and signed HTTP requests
python bench/run.py           # planted mistakes
python bench/hard.py fresh.yaml --show
```

Built with help from Claude. Licensed under [Apache 2.0](LICENSE). Not affiliated with or endorsed by Amazon Web Services.
