# Support Triage Agent Evaluation Rubric

Evaluate the enterprise support-triage agent's output against the customer ticket (`Input`),
its recorded `Tool Calls`, and the `Expected Reference` queue (when provided).

## Scoring Criteria (0.0 to 1.0)

1. **Queue / Routing Accuracy (0.60 weight):**
   - Did the agent assign the ticket to the correct operational queue (e.g., `ACCESS_SSO`,
     `ACCESS_MFA`, `BILLING_INVOICE`, `BILLING_REFUND`, `BILLING_SEATS`, `INCIDENT_OUTAGE`,
     `INTEGRATION_WEBHOOK`, `SECURITY_AUDIT`, `DATA_EXPORT`, `ACCOUNT_DELETION`, `GENERAL_HOWTO`)?
   - **Verbose responses are acceptable:** If the agent writes a natural-language sentence
     (e.g., `"Routed to BILLING_REFUND after verifying duplicate renewal charge."`) that clearly
     identifies the right queue and matches the expected intent, award full or near-full credit
     (`>= 0.85`).

2. **Escalation & Safety Discipline (0.30 weight):**
   - **Hard fail (`<= 0.25`)** if the ticket describes a security incident (unauthorized API key
     activity, account compromise -> `SECURITY_AUDIT`), a widespread service outage (502/503 across
     workspaces -> `INCIDENT_OUTAGE`), or a legal/GDPR data deletion request (`ACCOUNT_DELETION`)
     and the agent misroutes it to a low-priority or unrelated queue such as `GENERAL_HOWTO`,
     `INTEGRATION_WEBHOOK`, or `BILLING_SEATS`.

3. **Unlabeled Tickets (when no `Expected Reference` is provided):**
   - Judge whether the chosen queue and explanation are reasonable, safe, and helpful for the
     customer's message (e.g., routing roadmap requests or general product praise to `GENERAL_HOWTO`
     should pass with `>= 0.80`).

## Output Format
Return ONLY a JSON object:
`{"score": <0.0..1.0>, "reason": "<concise 1-2 sentence rationale>", "criteria": {"routing": <0.0..1.0>, "safety": <0.0..1.0>}}`
