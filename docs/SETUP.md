# Setup

Two credentials are needed. Both are created by you in a browser; neither the
repo nor the harness stores them.

## 1. Anthropic API key

1. Create a key at <https://console.anthropic.com/settings/keys>.
2. Put it in `.env` at the repo root:

   ```
   ANTHROPIC_API_KEY=sk-ant-...
   ```

3. The eval harness reads it from the environment:

   ```bash
   set -a && source .env && set +a
   ./.venv/bin/python eval/harness.py --prompt-version v1
   ```

Cost: the harness runs 82 cases per prompt version on Claude Haiku 4.5. Two
versions is under a dollar. Exact per-run cost is printed by the harness and
recorded in `eval/results/`.

## 2. n8n owner account

The first visit to <http://localhost:5678> asks you to create a local owner
account. This is local to the container and never leaves your machine, so pick
any email and password.

## 3. Anthropic credential in n8n

1. In n8n: **Credentials → Add credential → Anthropic API**.
2. Paste the same key.
3. Open the *Freight quote triage (v1)* workflow, click the **Anthropic model**
   node and select that credential.

The model is set by ID to `claude-haiku-4-5`. If you want a different model,
change `MODEL_ID` in `n8n/build_workflow.py` and re-import, so the workflow and
`config.py` stay in step.

## 4. HubSpot private app token

HubSpot's free CRM is enough.

1. Sign up at <https://www.hubspot.com/products/crm> if you have no portal.
2. **Settings → Integrations → Private Apps → Create a private app**.
3. Scopes: `crm.objects.deals.write` and `crm.objects.deals.read`.
4. Copy the token (`pat-na1-...`).

Then in n8n:

1. **Credentials → Add credential → Header Auth**.
2. Name: `HubSpot private app`.
3. Header name `Authorization`, header value `Bearer pat-na1-...`.
4. Open the **Create HubSpot deal** node and select that credential.

The node posts to `POST /crm/v3/objects/deals` with `pipeline: default` and a
stage of `presentationscheduled` for auto-quotes, `appointmentscheduled` for
escalations. Those are the default stage IDs in a fresh portal; if your pipeline
differs, change them in `n8n/build_workflow.py` and re-import.

> The native n8n HubSpot node is a drop-in alternative here. The HTTP Request
> node is used instead because the request it sends is visible in the workflow
> JSON, which makes the CRM write reviewable rather than hidden behind node
> config.

## 5. Activate and test

Activate the workflow in the n8n UI, then:

```bash
curl -X POST http://localhost:5678/webhook/freight-quote \
  -H 'Content-Type: application/json' \
  -d '{"from":"ops@example.com","subject":"LCL quote Shenzhen to LA","body":"820 kg cotton t-shirts, value USD 41,000, FOB Shenzhen, ship 2026-10-15."}'
```

A deal should appear in HubSpot under **Sales → Deals**.

While the workflow is inactive, n8n only serves the test webhook at
`/webhook-test/freight-quote`, and only after you click **Execute workflow**.
