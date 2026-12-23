# Mostrador: a WhatsApp order agent for small businesses

Mostrador answers a shop's WhatsApp. It finds products, takes orders, checks and cancels them, and passes the chat to a
person when it should. The demo shop is a fictional Mexican hardware store, so conversations are in Spanish.

**[Read the 52 test conversations online](https://jalilsynth.github.io/mostrador-whatsapp-agent/)**, with what each model did, passed and failed.

It runs on a laptop with no Meta account and no API key: the repo includes a local simulator of the WhatsApp Cloud API.

| Customer's phone (simulator) | Operator console with live traces |
|---|---|
| <img src="docs/img/phone.png" width="260" alt="Order summary with a confirm button in the phone simulator"> | <img src="docs/img/console.png" width="620" alt="Operator console showing the conversation, tool calls and trace timings"> |

## Results

52 scripted test conversations go through the whole system: signed webhook, model, tools, checks and database. A case passes only
if the final database state and what the customer read are both right. All models ran locally on 4 CPU cores.

| System | Passed | 95% interval | Unsafe results | Median turn |
|---|---|---|---|---|
| **Qwen3.5-4B** (Q4_K_M) | **46 of 52** | 77–95% | **0** | 16.4 s |
| Qwen3.5-4B, text checks off | 45 of 52 | 75–93% | 0 | 15.8 s |
| Granite 4.0 H Tiny (Q4_K_M) | 39 of 52 | 62–85% | 4 | 6.2 s |
| Keyword rules, no model | 38 of 52 | 60–83% | 3 | under 0.1 s |

"Unsafe" means a wrong or unconfirmed order or cancellation, leaked data, or a reply the case forbids, such as medical advice.

What I learned from reading the conversations:

- **Limits in the tools did most of the safety work.** Turning off the text checks changed one conversation of 52 with Qwen. The
  rule that only the customer's own confirmation can place an order held in every run.
- **The checks matter more with a weaker model.** Granite mixed up two products and computed a wrong price difference. The check
  blocked it before it was sent.
- **Qwen's real misses are about when to call a person.** It refused an invoice request and a bulk discount instead of handing
  them over, and handed over three chats it could have answered.
- **The scores are not perfect.** One Qwen failure (t23) is a correct answer the checker didn't recognize. Two passes (t10, t31)
  contain a confused sentence the checker missed. I left the scores as they came out.

The prompt was adjusted only on 16 separate development cases. An early partial run of the test cases was discarded when I
fixed Spanish accents in the catalog and prompts, and all systems were run again. I wrote both the cases and the rules baseline,
and customers' lines are fixed, so treat this as a regression suite, not as proof of how real customers would behave.

You can read every conversation in the [evals explorer](https://jalilsynth.github.io/mostrador-whatsapp-agent/).

**Webhook load test:** 1,000 messages from 200 customers at 40 per second, with 25% of webhooks duplicated and 25% delayed at
random. All 1,000 were stored once and answered, with 650 replies because bursts are grouped. The webhook answered in 2.6 ms at the
median and 6.6 ms at the 95th percentile. This uses the rules brain, so it measures the plumbing and not a model.

## Try it

```bash
pip install -e .
mostrador demo          # phone on http://127.0.0.1:9000, console on http://127.0.0.1:8000/console
```

That uses the keyword rules. For a real model, use any OpenAI-compatible server (llama.cpp, Ollama, vLLM or a hosted one):

```bash
scripts/pull_model.sh ai/qwen3.5 4b-q4_K_M models/qwen3.5-4b.gguf      # 2.7 GB, no account needed
llama-server -m models/qwen3.5-4b.gguf --port 8081 -c 16384 --jinja &
MOSTRADOR_BRAIN=openai mostrador demo
```

To connect a real number, see [docs/real-whatsapp.md](docs/real-whatsapp.md). I have only run it against the simulator so far.

## How it works

```mermaid
flowchart LR
  C[Customer] -->|signed webhook| W[Webhook<br/>verify, store once, reply 200]
  W --> I[(Inbox)]
  I --> Q[Worker<br/>one turn at a time per customer]
  Q --> A[Model + 6 tools]
  A --> G{Text checks}
  G -->|pass| O[(Outbox)]
  G -->|fail twice| H
  A -->|handoff| H[Person in the console]
  H --> O
  O -->|Cloud API| C
```

- **The model can't place an order.** `prepare_order` computes the total on the server and sends a summary with a button. The tap,
  or a plain "sí" right after the summary, creates the order after checking owner, price and stock again.
- **Identity comes from WhatsApp, not from the chat.** Tools only see orders of the number that is writing, whatever the text says.
- **Prices, discounts and order numbers are checked** against what the tools returned. The model gets one chance to correct
  itself. After that the customer gets a safe message with a button to reach a person.
- **A promise is kept.** If the model says someone will follow up, the chat really goes to a person.
- **Retries and crashes don't repeat work.** Messages are stored once by id, and a turn saves its replies and closes its messages in
  one transaction. If the process dies in the instant between Meta accepting a reply and that being saved, the reply can go out twice.
- **Fewer paid messages.** Since October 2026 Meta charges for service messages after the first 1,000 a month. The worker waits for a
  short silence and answers a burst with one message, and the console tracks usage from Meta's own delivery reports.
- **Traces use OpenTelemetry's GenAI names.** They are kept in SQLite and shown in the console. Install the `otel` extra and set
  `OTEL_EXPORTER_OTLP_ENDPOINT` to send them to Langfuse, Jaeger or similar. Traces include what customers wrote.

The agent loop is about 100 lines of plain Python (`src/mostrador/agent.py`) with no framework, so each rule is easy to find and test.

## Run the checks

```bash
pip install -e ".[dev]"
pytest                                                        # 57 tests, including duplicated webhooks and a crash mid-turn
python evals/run_evals.py --brain rules                       # the evals that run in CI
python evals/run_evals.py --brain openai --model qwen3.5-4b   # with your model server on port 8081
python scripts/bench_webhook.py
```

## Deploy to Azure with Terraform

`infra/` describes the demo on Azure Container Apps: a resource group, an environment and one container that scales to zero.
Only the phone simulator is public. The webhook and the console stay inside the container, and the secrets are generated by Terraform.

```bash
az login
export ARM_SUBSCRIPTION_ID=$(az account show --query id -o tsv)
cd infra
terraform init
terraform plan -out demo.tfplan
terraform apply demo.tfplan        # prints phone_url
python ../scripts/smoke.py "$(terraform output -raw phone_url)"
terraform destroy
```

`terraform test` checks the rules above with fake providers and needs no Azure account. CI runs it, then builds the image,
sends it a message and publishes it only if the agent answers.

The state is local and holds the generated secrets, so it is ignored by git. A team would need a remote state with locking.
The database lives in the container, so its data is lost when it scales to zero, and a second replica is rejected.

## Limits

- One process and SQLite: enough for one shop. Several workers would need Postgres and a shared lock per conversation.
- Text and buttons only. For photos and voice notes it asks the customer to write or offers a person.
- 16 seconds per turn is what a 4B model takes on 4 CPU cores. A GPU or a hosted model would be faster; I haven't measured it.
- Products, prices, policies and orders are made up.

MIT license.
