# Operations — private pilot stage

HomeCycle is a solo-built Django/PWA MVP with no external users, no public deployment selected, no paid plan, and no launch date. Day-one operations should be limited to a small consent-based research pilot. This is not a public-service launch plan.

## Daily cycle and customer-visible steps

1. Founder reviews the interview/pilot schedule and open product issues.
2. Confirm each participant's consent and the household's test scope.
3. Set up one test household and one recurring care task; explain that the log depends on manual completion entry.
4. Observe the participant and, where possible, a second household member logging a real completion.
5. Record setup time, confusion, correction requests, and whether the second member returns without prompting.
6. Respond to support or privacy requests; do not ask participants to enter sensitive household details.
7. Review errors and data integrity; pause the pilot if completion records are lost or visible to the wrong household.
8. At the end of each week, review use and decide whether the next household can be added safely.

## Suppliers and service costs

No provider has been selected. Prices below are official published starting points, not quotes for HomeCycle and not entered as actual costs in `numbers.json`.

| Candidate | Published price checked 2026-10-26 | Fit / limitation |
|---|---|---|
| [Railway](https://railway.com/pricing) | Free plan: $0/month with $1 of monthly usage credits and a 0.5 GB / 1 vCPU per-service limit; Hobby: $5/month including $5 of usage. USD. | Candidate for a low-cost Django prototype; usage beyond included credits is extra. Production suitability, database, backups, and regional latency need testing. |
| [Fly.io](https://docs.fly.io/about/pricing) | Smallest always-on Machine: $2.19 per 30 days; Managed Postgres starts at $38/month, plus storage. USD; price varies by region and usage. | Candidate for app hosting; a database materially changes the bill. The lowest compute price is not a complete production stack. |

Before selecting a provider, verify backups/restores, database durability, secrets, HTTPS, Philippine user latency, data export/deletion, and the full bill. No domain, email provider, payment processor, or monitoring service has been selected. Do not use a “free” plan as a promise of zero total cost.

## People and rota

| Role | Owner | Current commitment |
|---|---|---|
| Product/build, deployment, support, privacy requests | Solo founder | Available hours per week unknown; measure time spent during the pilot. |
| Interview recruitment and moderation | Solo founder | 10–15 household interviews proposed by the board; no participants recruited yet. |
| Customer support / incident response | Solo founder | No SLA promised; pause pilot if a security or data-integrity issue occurs. |

No employees or contractors are planned. No wage or payroll estimate is included; founder time is a real cost even if unpaid.

## Pilot SOPs

### Participant onboarding
1. Explain the pilot purpose, data collected, manual logging requirement, and that the product is not a fairness monitor.
2. Obtain clear consent before creating a test account or recording feedback.
3. Ask the household to choose one routine; do not import unrelated private notes.
4. Invite the second member only with the first participant's consent and the second member's own consent.
5. Observe setup without coaching first; note errors rather than silently correcting them.

### Task completion and correction
1. Participant records a completion only after the task; attribution remains optional.
2. If a date or member is wrong, use the product's correction/undo flow and record the confusion.
3. Never treat absence of a record as proof a task was not done.
4. If history appears inconsistent, pause interpretation and preserve the issue details without collecting extra household data.

### Support or privacy request
1. Acknowledge the request and stop any research use of the affected data.
2. Identify the affected household and data without forwarding private records to other participants.
3. Escalate any cross-household visibility or account-access issue as a pilot stop condition.
4. Complete the product's available deletion/correction process and confirm the result to the participant.
5. Record the incident without storing unnecessary personal details; seek qualified advice for a reportable breach.

### Weekly review and release
1. Review errors, support requests, completion history accuracy, and second-member use.
2. Back up the database only using the selected host's documented process; test a restore before adding more households.
3. Deploy only after a smoke test of sign-in, invitations, task completion, correction, and household isolation.
4. Keep a rollback path; stop onboarding if a release affects private data or shared-task records.

These are proposed SOPs. Backup, deletion, and restore procedures must be verified against the eventual hosting provider before a real pilot.

## Tools

- Existing product: Django/PWA source in this repository; no production host or live domain selected.
- No payments, CRM, email delivery, analytics, or help-desk service has been selected.
- Use a simple, access-controlled issue log and interview notes; do not put participant details into a public repository.

## Philippines registration and privacy checks

Before operating commercially, confirm the appropriate entity, registrations, and local permits for the founder's city with the relevant authority or an accountant/lawyer:

- [DTI BNRS registration guide](https://bnrs.dti.gov.ph/resources/registration-guide) describes online sole-proprietor business-name registration and territorial scope.
- [BIR NewBizReg](https://web-services.bir.gov.ph/newbizreg/index.html) is the Bureau of Internal Revenue's registration portal.
- The local city/municipality Business Permits and Licensing Office must confirm local business permit requirements; the city is not known.
- The [National Privacy Commission FAQ](https://privacy.gov.ph/pips-and-pics/faqs/) says mandatory registration of data-processing systems applies under stated conditions (including certain scale/risk conditions), with voluntary registration also available. Assess HomeCycle's actual processing and obligations before pilot/public use; this memo is not legal advice.

## Ten-item risk register

| Risk | Likelihood / impact | Response |
|---|---|---|
| Hosting bill exceeds the near-zero budget | Medium / high | Select a capped provider; set billing alerts; do not add households until costs are understood. |
| Database backup is missing or cannot be restored | Medium / high | Verify backup and restore before real pilot data; keep a rollback plan. |
| Invitation exposes another household's data | Low / critical | Test household isolation and invite expiry/revocation; stop pilot on any cross-household leak. |
| The second member never joins | High / high | Observe second-member activation; stop treating the shared record as validated if it does not happen. |
| Manual completion entry becomes another chore | High / high | Measure logging effort; test one routine before expanding. |
| Participants interpret a log as proof of fairness | Medium / high | Explain that logs can be incomplete and do not measure labor fairness. |
| Stale or incorrect records reduce trust | Medium / high | Test correction/undo; investigate missing or duplicate entries; do not infer work from absent data. |
| A participant asks for deletion or correction | Medium / medium | Provide a clear response path and verify removal/correction in the selected storage system. |
| A release breaks sign-in or task history | Medium / high | Smoke test critical paths, back up, and roll back before onboarding more households. |
| Legal or privacy obligations are misunderstood | Medium / high | Confirm with Philippine authorities and qualified professionals before commercial launch. |
