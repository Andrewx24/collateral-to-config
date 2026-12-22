# Acme Industrial Supply — Collections Playbook

## Payment Terms
Standard payment terms are Net 30 from the invoice date.

## Dunning Cadence
- 3 days before due date: send a courtesy email using the `gentle_reminder` template.
- 7 days past due: send the `first_overdue` email reminding the customer of the open balance.
- 21 days past due: place a collections call to the customer's accounts payable contact.
- 30 days past due: send the `final_notice` email warning of potential service hold.
- 45 days past due: escalate the account to billing management.

## Escalation
All escalations should be routed to ar-escalations@acme-industrial.example.

## Exceptions
- For strategic enterprise accounts, hold off on reminders for a while and check with sales before escalating.
