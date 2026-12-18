# Acme Industrial Supply collections playbook

Company: Acme Industrial Supply

Payment terms: Net 30.

Escalation: route anything unpaid past a month to the collections lead at escalate@acme.example.

## Cadence

- 3 days before due, send a reminder using reminder
- On the due date, send the notice using due_notice
- 7 days past due, send a past due email using past_due
- 14 days past due, call the customer
- 30 days past due, escalate to the escalation contact

## Notes

Also email a courtesy note ten days prior to the due date using courtesy.

Please use judgment on whether to waive fees for long-standing customers who ask nicely.
